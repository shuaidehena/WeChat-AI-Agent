"""Major UI/worker contracts with isolated storage and substituted providers."""
import json
import sys
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace

import pytest

from desktop import worker
from desktop.data import save_identity
from desktop.input_compat import UnicodeInputBridge, insert_text, read_clipboard


@pytest.fixture(scope="module")
def tk_root():
    root = tk.Tk()
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def editor(tk_root):
    root = tk_root
    entry = ttk.Entry(root)
    entry.pack()
    bridge = UnicodeInputBridge(root)
    try:
        old = read_clipboard(root)
    except tk.TclError:
        old = ""
    yield root, entry, bridge
    root.clipboard_clear()
    root.clipboard_append(old)
    root.update()
    entry.destroy()


def test_chinese_unicode_clipboard_roundtrip_and_selection(editor):
    root, entry, bridge = editor
    text = "中文联系人ABC123"
    root.clipboard_clear()
    root.clipboard_append(text)
    root.update()
    assert read_clipboard(root) == text
    assert bridge.action(entry, "paste") == "break"
    assert entry.get() == text
    bridge.action(entry, "all")
    bridge.action(entry, "copy")
    root.update()
    assert read_clipboard(root) == text
    bridge.action(entry, "cut")
    assert entry.get() == ""
    bridge.action(entry, "paste")
    assert entry.get() == text
    bridge.action(entry, "all")
    insert_text(entry, "替换")
    assert entry.get() == "替换"


def test_layout_independent_shortcuts_and_readonly_guard(editor):
    root, entry, bridge = editor
    root.clipboard_clear()
    root.clipboard_append("中文粘贴")
    root.update()
    event = SimpleNamespace(widget=entry, keycode=86, state=4, keysym="unrelated")
    assert bridge.on_key(event) == "break"
    assert entry.get() == "中文粘贴"
    entry.configure(state="readonly")
    bridge.action(entry, "paste")
    assert entry.get() == "中文粘贴"


def test_identity_save_preserves_other_fields(tmp_path):
    (tmp_path / "storage").mkdir()
    path = tmp_path / "storage/profile.json"
    path.write_text('{"extra": 5}', encoding="utf-8")
    save_identity({"name": " 本人 ", "current_status": "学生", "hobbies": "阅读，音乐,编程"}, tmp_path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == {"extra": 5, "name": "本人", "current_status": "学生", "hobbies": ["阅读", "音乐", "编程"]}


@pytest.fixture
def events(monkeypatch):
    result = []
    monkeypatch.setattr(worker, "emit", lambda kind, **data: result.append((kind, data)))
    monkeypatch.setitem(sys.modules, "llm.config", SimpleNamespace(llm_config=SimpleNamespace(validate=lambda _: None)))
    return result


@pytest.mark.parametrize("success", [True, False])
def test_friend_profile_success_and_failure(monkeypatch, events, success):
    from history.source import WeChatDBError
    calls = []
    class Builder:
        def __init__(self, friend_id, name, progress=None):
            calls.append((friend_id, name))
        def update_profile(self):
            return object() if success else None
    monkeypatch.setitem(sys.modules, "memory.profile_builder", SimpleNamespace(ProfileBuilder=Builder))
    request = {"operation": "friend_profile", "friend_id": "demo", "name": "测试联系人"}
    if success:
        worker.run(request)
        assert events[-1][0] == "profile_result"
    else:
        with pytest.raises(WeChatDBError):
            worker.run(request)
        assert not any(kind == "profile_result" for kind, _ in events)
    assert calls == [("demo", "测试联系人")]


@pytest.mark.parametrize("has_messages,save_ok", [(False, True), (True, False), (True, True)])
def test_personal_profile_empty_save_failure_and_success(monkeypatch, events, has_messages, save_ok):
    from history.source import WeChatDBError
    calls = []
    collected = {"my_messages": [{"text": "本人消息"}] if has_messages else [], "all_history": [],
                 "sources": {"demo": 1}, "raw_count": 1, "files_read": 1}
    class Analyzer:
        def __init__(self, use_llm):
            calls.append(use_llm)
        def analyze(self, *args, **kwargs):
            return SimpleNamespace(message_count=1)
    class Storage:
        def save(self, style, *, stats_only):
            assert stats_only
            calls.append("save")
            return save_ok
    monkeypatch.setitem(sys.modules, "personal.history_reader", SimpleNamespace(HistoryReader=lambda: SimpleNamespace(collect=lambda: collected)))
    monkeypatch.setitem(sys.modules, "personal.style_analyzer", SimpleNamespace(StyleAnalyzer=Analyzer))
    monkeypatch.setitem(sys.modules, "personal.style_storage", SimpleNamespace(StyleStorage=Storage))
    request = {"operation": "personal_profile", "use_llm": False}
    if has_messages and save_ok:
        worker.run(request)
        assert events[-1][0] == "personal_result"
        assert events[-1][1]["mode"] == "仅本地统计"
    else:
        with pytest.raises(WeChatDBError):
            worker.run(request)
        assert not any(kind == "personal_result" for kind, _ in events)
    if not has_messages:
        assert calls == []


def test_agent_preview_defaults_no_send_and_cleanup(monkeypatch, events):
    calls = []
    class Runner:
        def __init__(self, **kwargs):
            calls.append(kwargs)
            self._state = SimpleNamespace(value="RUNNING")
        def start(self):
            calls.append("start")
        def stop(self):
            calls.append("stop")
    monkeypatch.setitem(sys.modules, "system.runner", SimpleNamespace(AgentRunner=Runner))
    monkeypatch.setitem(sys.modules, "wechat.window", SimpleNamespace(WeChatWindow=lambda: SimpleNamespace(find=lambda: True)))
    worker.run({"operation": "agent", "interval": 3})
    assert calls == [{"auto_send": False, "listen_interval": 3}, "start", "stop"]


def test_calibration_not_saved_is_not_success(monkeypatch, events, tmp_path):
    from history.source import WeChatDBError
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setitem(sys.modules, "wechat.window", SimpleNamespace(WeChatWindow=lambda: SimpleNamespace(find=lambda: True)))
    monkeypatch.setattr(worker.runpy, "run_path", lambda *args, **kwargs: None)
    with pytest.raises(WeChatDBError):
        worker.run({"operation": "calibrate"})


def test_personal_identity_and_style_reach_real_prompt():
    from agent.prompt import PromptBuilder
    from personal.style_schema import PersonalStyle
    text = PromptBuilder().build(message={"content": "今天怎么样"},
        profile={"name": "测试本人", "current_status": "学生", "hobbies": ["阅读"]},
        personal_style=PersonalStyle(message_count=10, summary="偏爱简短回答", tone=["口语化"]))
    assert "测试本人" in text and "学生" in text and "阅读" in text and "偏爱简短回答" in text


def test_custom_account_discovery_and_ambiguity(monkeypatch, tmp_path):
    from history.source import archive as db
    first = tmp_path / "custom/account1/Msg"
    first.mkdir(parents=True)
    (first / "MicroMsg.db").touch()
    monkeypatch.delenv("WECHAT_DATA_DIR", raising=False)
    monkeypatch.setattr(db, "_account_bases", lambda: [tmp_path / "custom", tmp_path / "custom"])
    assert db.find_account_dir() == first.parent.resolve()
    second = tmp_path / "custom/account2/Msg"
    second.mkdir(parents=True)
    (second / "MicroMsg.db").touch()
    with pytest.raises(db.WeChatDBError, match="2"):
        db.find_account_dir()
    assert db.find_account_dir(first.parent) == first.parent.resolve()


def test_real_friend_profile_pipeline_and_prompt_with_stub_provider(tmp_path):
    from memory.profile_builder import ProfileBuilder
    from memory.friend_history_reader import FriendHistoryReader
    from memory.profile import FriendProfile
    from agent.prompt import PromptBuilder
    from personal.style_schema import PersonalStyle
    history = [{"sender": "friend", "text": "我最近很喜欢天文摄影"},
               {"sender": "me", "text": "下次一起去拍星空"}]
    (tmp_path / "demo.jsonl").write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in history), encoding="utf-8")
    prompts = []
    def fake_chat(prompt, task, **kwargs):
        prompts.append((prompt, task))
        from memory.person_model import empty_model
        data = empty_model()
        data["person_profile"] = {"summary":{"statement":"喜欢天文摄影", "judgment_type":"明确事实", "confidence":"高", "evidence_ids":["e1"]}}
        data["evidence"] = [{"id":"e1", "source_id":"demo:1", "time":"", "sender":"friend", "quote":"我最近很喜欢天文摄影"}]
        return json.dumps(data, ensure_ascii=False)
    builder = ProfileBuilder.__new__(ProfileBuilder)
    builder.friend_id, builder.friend_name = "demo", "测试朋友"
    builder.profile = FriendProfile(friend_id="demo", name="测试朋友")
    builder._profile_path = str(tmp_path / "profile.json")
    builder._history_reader = FriendHistoryReader("demo", str(tmp_path))
    builder._vm = SimpleNamespace(list_all=lambda **_: [], count=lambda: 0)
    builder._llm = SimpleNamespace(chat=fake_chat)
    profile = builder.update_profile()
    assert profile.summary == "喜欢天文摄影"
    saved = json.loads((tmp_path / "profile.json").read_text(encoding="utf-8"))
    assert saved["summary"] == profile.summary
    assert "我最近很喜欢天文摄影" in prompts[0][0] and prompts[0][1] == "profile"
    text = PromptBuilder().build(message={"content": "今晚去拍照吗"},
        friend_profile_text=builder.get_profile_text(), personal_style=PersonalStyle())
    assert "喜欢天文摄影" in text
    before = (tmp_path / "profile.json").read_bytes()
    builder._llm = SimpleNamespace(chat=lambda *args, **kwargs: "[错误] API Key 无效")
    assert builder.update_profile() is None
    assert "API Key" in builder.last_error
    assert (tmp_path / "profile.json").read_bytes() == before


def test_personal_model_failure_never_overwrites_existing_profile(monkeypatch, events):
    from history.source import WeChatDBError
    from personal.style_analyzer import StyleAnalyzer
    collected = {"my_messages": [{"sender": "me", "text": "今天一起去图书馆读书"}],
                 "all_history": [], "sources": {}, "raw_count": 1, "files_read": 1}
    monkeypatch.setitem(sys.modules, "personal.history_reader", SimpleNamespace(HistoryReader=lambda: SimpleNamespace(collect=lambda: collected)))
    fake_llm = SimpleNamespace(config=SimpleNamespace(is_configured=lambda _: True), chat=lambda *args, **kwargs: "[错误] API Key 无效")
    monkeypatch.setattr(StyleAnalyzer, "_get_llm", lambda _: fake_llm)
    saved = []
    monkeypatch.setitem(sys.modules, "personal.style_storage", SimpleNamespace(StyleStorage=lambda: SimpleNamespace(save=lambda style: saved.append(style))))
    with pytest.raises(WeChatDBError, match="原有个人画像已保留"):
        worker.run({"operation": "personal_profile", "use_llm": True})
    assert saved == []
