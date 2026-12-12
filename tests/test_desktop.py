"""Desktop boundary checks. No WeChat access, model calls, or real storage."""
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from desktop.data import contacts, history_page, save_models, save_preferences
from desktop.tasks import TaskManager


def test_models_preserve_secrets_comments_and_unrelated_settings(tmp_path):
    path = tmp_path / ".env"
    path.write_text("# custom\nLLM_CHAT_API_KEY=old-secret\nCUSTOM_URL=https://localhost\nLLM_CHAT_MODEL=old\nLLM_CHAT_MODEL=duplicate\n", encoding="utf-8")
    save_models(path, {"LLM_CHAT_API_KEY": "", "LLM_CHAT_MODEL": "new"})
    text = path.read_text(encoding="utf-8")
    assert "LLM_CHAT_API_KEY=old-secret" in text
    assert "# custom" in text and "CUSTOM_URL=https://localhost" in text
    assert text.count("LLM_CHAT_MODEL=") == 1
    assert "LLM_CHAT_MODEL=new" in text


@pytest.mark.parametrize("values", [
    {"LLM_CHAT_API_KEY": "secret\nINJECT=1"},
    {"LLM_CHAT_PROVIDER": "unknown"},
    {"ARBITRARY": "value"},
])
def test_invalid_models_do_not_modify_file(tmp_path, values):
    path = tmp_path / ".env"
    path.write_text("unchanged", encoding="utf-8")
    with pytest.raises(ValueError):
        save_models(path, values)
    assert path.read_text() == "unchanged"


def test_history_streams_filters_and_paginates(tmp_path):
    path = tmp_path / "friend.jsonl"
    records = [{"time": "2026-11-10 12:00:00", "sender": "me" if i % 2 else "friend", "text": f"hello {i}"} for i in range(205)]
    path.write_text("\n".join(json.dumps(row) for row in records) + '\n{broken\n[]\n', encoding="utf-8")
    rows, total, invalid = history_page(path, page=2)
    assert len(rows) == 5 and total == 205 and invalid == 2
    rows, total, _ = history_page(path, sender="我", keyword="hello", start="2026-11-10", end="2026-11-10")
    assert total == 102 and len(rows) == 100
    assert all(row[1] == "我" for row in rows)
    assert history_page(path, end="2026-11-09")[1] == 0
    with pytest.raises(ValueError):
        history_page(path, start="2026-11-11", end="2026-11-10")


def test_history_newest_first_across_pages_and_timezones(tmp_path):
    records = [
        {"time": "2026-11-09 10:00:00", "sender": "me", "text": "较旧"},
        {"time": "2026-11-10T10:00:00+08:00", "sender": "friend", "text": "相同时间第一条"},
        {"time": "2026-11-10T03:00:00+00:00", "sender": "me", "text": "最新"},
        {"time": "2026-11-10 10:00:00", "sender": "friend", "text": "相同时间后一条"},
        {"time": "", "sender": "me", "text": "未知时间"},
    ]
    path = tmp_path / "history.jsonl"
    payload = "\n".join(json.dumps(row, ensure_ascii=False) for row in records)
    path.write_text(payload, encoding="utf-8")
    first, total, invalid = history_page(path, size=2)
    second, _, _ = history_page(path, size=2, page=1)
    last, _, _ = history_page(path, size=2, page=2)
    assert [row[2] for row in first] == ["最新", "相同时间后一条"]
    assert [row[2] for row in second] == ["相同时间第一条", "较旧"]
    assert last[0][2] == "未知时间" and total == 5 and invalid == 0
    assert [row[2] for row in history_page(path, sender="我")[0]] == ["最新", "较旧", "未知时间"]
    assert path.read_text(encoding="utf-8") == payload


def test_contacts_only_include_top_level_history(tmp_path):
    (tmp_path / "storage/history/backup").mkdir(parents=True)
    (tmp_path / "storage/history/friend.jsonl").touch()
    (tmp_path / "storage/history/backup/old.jsonl").touch()
    (tmp_path / "storage/name_map.json").write_text('{"演示联系人": "friend"}', encoding="utf-8")
    result = contacts(tmp_path)
    assert len(result) == 1 and result[0]["name"] == "演示联系人"


def test_preferences_validate_before_write(tmp_path):
    for interval in ("nan", "inf", "0", "4000"):
        with pytest.raises(ValueError):
            save_preferences({"interval": interval}, tmp_path)
    with pytest.raises(ValueError):
        save_preferences({"interval": "2", "account_dir": str(tmp_path)}, tmp_path)
    assert not (tmp_path / "storage/desktop_settings.json").exists()
    save_preferences({"interval": "2"}, tmp_path)
    assert json.loads((tmp_path / "storage/desktop_settings.json").read_text())["interval"] == 2


def test_task_manager_refuses_overlapping_operations():
    manager = TaskManager()
    manager.process = object()
    with pytest.raises(RuntimeError):
        manager.start("extract", name="test")


@pytest.mark.parametrize("input_text", ["stop\n", ""])
def test_stop_disables_agent_before_interrupt(monkeypatch, input_text):
    from desktop import worker
    agent = SimpleNamespace(auto_send=True)
    fake_runner = SimpleNamespace(auto_send=True, _agent=agent)
    monkeypatch.setattr(worker, "runner", fake_runner)
    monkeypatch.setattr(sys, "stdin", io.StringIO(input_text))
    observed = []
    monkeypatch.setattr(worker._thread, "interrupt_main", lambda: observed.append((fake_runner.auto_send, agent.auto_send)))
    worker.watch_stop()
    assert observed == [(False, False)]
    worker.cancelled.clear()


def test_worker_does_not_report_failed_extraction_as_success(monkeypatch):
    from desktop import worker
    from history.source import WeChatDBError
    class FakeCollector:
        def __init__(self, progress=None):
            pass
        def collect(self, **kwargs):
            raise WeChatDBError("联系人精确匹配到 2 个")
    monkeypatch.setitem(sys.modules, "tools.history_collector", SimpleNamespace(HistoryCollector=FakeCollector))
    with pytest.raises(WeChatDBError):
        worker.run({"operation": "extract", "name": "same"})


def test_worker_uses_existing_collector_and_returns_summary(monkeypatch):
    from desktop import worker
    calls, events = [], []
    class FakeCollector:
        def __init__(self, progress=None):
            pass
        friend_id = "demo"
        summary = {"display_name": "Demo", "wxid": "wxid_demo", "message_count": 3}
        def collect(self, **kwargs):
            calls.append(kwargs)
        def save_path(self):
            return "local.jsonl"
    monkeypatch.setitem(sys.modules, "tools.history_collector", SimpleNamespace(HistoryCollector=FakeCollector))
    monkeypatch.setattr(worker, "emit", lambda kind, **data: events.append((kind, data)))
    worker.run({"operation": "extract", "wxid": "wxid_demo", "account_dir": "account"})
    assert calls == [{"contact_name": None, "wxid": "wxid_demo", "account_dir": "account"}]
    assert events[-1][0] == "result" and events[-1][1]["message_count"] == 3


def test_real_subprocess_reports_error_and_releases():
    manager = TaskManager()
    manager.start("invalid-operation")
    seen = []
    try:
        while True:
            event = manager.events.get(timeout=15)
            seen.append(event)
            if event[0] == "exit":
                break
        assert seen[-1] == ("exit", 1)
        assert any(kind == "event" and value["kind"] == "error" for kind, value in seen)
        assert not any(kind == "event" and value["kind"] == "done" for kind, value in seen)
    finally:
        if manager.process.poll() is None:
            manager.process.kill()
            manager.process.wait()
        manager.release()
    assert not manager.busy
