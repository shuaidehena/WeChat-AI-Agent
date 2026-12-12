"""No downloads or real model requests: exercise lazy loading and wait bounds."""
import json
import threading
import time
import subprocess
import sys
from types import SimpleNamespace

import pytest

from desktop.progress import ProfileProgress, ProfileDeadlineError
from llm.deadline import call_with_deadline


def test_concurrent_first_use_initializes_one_shared_embedding(monkeypatch):
    import memory.embedding as module
    from concurrent.futures import ThreadPoolExecutor
    built, model = [], object()
    def initialize():
        built.append(True)
        time.sleep(0.02)
        return model
    monkeypatch.setattr(module, "_shared_model", None)
    monkeypatch.setattr(module, "EmbeddingModel", initialize)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: module.get_embedding_model(), range(8)))
    assert all(result is model for result in results) and len(built) == 1


def test_real_vector_database_read_does_not_load_model(monkeypatch, tmp_path):
    from memory import vector_memory as module
    loaded = []
    model = SimpleNamespace(encode=lambda _: [1.0, 0.0], encode_batch=lambda texts: [[1.0, 0.0] for _ in texts])
    monkeypatch.setattr(module, "_get_embedding", lambda: loaded.append(True) or model)
    vm = module.VectorMemory("lazy_test", persist_dir=str(tmp_path))
    assert loaded == [] and vm.count() == 0 and vm.list_all() == []
    vm._collection.add(ids=["seed"], documents=["已有记忆"], embeddings=[[1.0, 0.0]])
    assert vm.count() == 1 and vm.list_all()[0]["text"] == "已有记忆"
    assert loaded == []
    result = vm.search("记忆", limit=1)
    assert result[0]["text"] == "已有记忆" and len(loaded) == 1
    mid = vm.add("新增记忆", {"type": "test"})
    vm.update(mid, "修改记忆", {"type": "test"})
    vm.add_batch(["批量记忆"], [{"type": "test"}])
    assert len(loaded) == 1


def test_profile_stages_have_measured_durations_and_model_limit():
    now, events = [0.0], []
    progress = ProfileProgress(lambda kind, **data: events.append((kind, data)), clock=lambda: now[0])
    progress("read_history", "读取")
    now[0] = 2.0
    progress("model", "等待")
    assert events[-1][1]["limit_seconds"] == 30
    now[0] = 5.0
    progress("save", "保存")
    now[0] = 5.2
    progress.finish()
    timing = events[-1][1]
    assert timing["seconds"] == 5.2
    assert [stage["seconds"] for stage in timing["stages"]] == [2.0, 3.0, 0.2]


def test_late_model_result_cannot_reach_save_stage():
    now, events = [0.0], []
    progress = ProfileProgress(lambda kind, **data: events.append((kind, data)), clock=lambda: now[0])
    progress("model", "等待")
    now[0] = 30.1
    with pytest.raises(ProfileDeadlineError):
        progress("save", "保存")
    assert not any(data.get("stage") == "save" for _, data in events)


def test_total_wait_timeout_discards_late_response(tmp_path):
    release, completed = threading.Event(), threading.Event()
    path = tmp_path / "profile.json"
    path.write_text("old profile")
    def request():
        release.wait(2)
        completed.set()
        return "late profile"
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            response = call_with_deadline(request, 0.03)
            path.write_text(response)
        assert time.monotonic() - started < 1
    finally:
        release.set()
    assert completed.wait(1)
    assert path.read_text() == "old profile"


def test_windows_stop_interrupts_model_wait_promptly():
    script = '''
import sys, threading, time
from desktop.worker import watch_stop
from llm.deadline import call_with_deadline
threading.Thread(target=watch_stop, daemon=True).start()
try:
    print("READY", flush=True)
    call_with_deadline(lambda: time.sleep(10), 30)
except KeyboardInterrupt:
    print("CANCELLED", flush=True)
'''
    process = subprocess.Popen([sys.executable, "-u", "-c", script], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == "READY"
        started = time.monotonic()
        process.stdin.write("stop\n")
        process.stdin.flush()
        stdout, stderr = process.communicate(timeout=3)
        assert process.returncode == 0 and "CANCELLED" in stdout, stderr
        assert time.monotonic() - started < 3
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


@pytest.mark.parametrize("task", ["profile", "chat"])
def test_profile_request_retries_and_deadline_do_not_change_chat(monkeypatch, task):
    import llm.client as module
    options, requests, bounds = [], [], []
    cfg = SimpleNamespace(validate=lambda: None, timeout=120, provider="test", model="test-model", max_tokens=99, temperature=0.3)
    api = SimpleNamespace()
    api.with_options = lambda **kwargs: options.append(kwargs) or api
    def create(**kwargs):
        requests.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"summary":"测试"}'))])
    api.chat = SimpleNamespace(completions=SimpleNamespace(create=create))
    client = module.LLMClient.__new__(module.LLMClient)
    client.config = SimpleNamespace(get=lambda _: cfg)
    monkeypatch.setattr(client, "_get_openai_client", lambda _: api)
    monkeypatch.setattr(module, "call_with_deadline", lambda call, seconds: bounds.append(seconds) or call())
    assert client.chat("fixture", task=task)
    assert options == ([{"max_retries": 0}] if task == "profile" else [])
    assert bounds == ([30] if task == "profile" else [])
    assert requests[0]["timeout"] == (30 if task == "profile" else 120)


def test_friend_profile_reports_full_pipeline_without_model_load(monkeypatch, tmp_path):
    import memory.profile_builder as module
    from memory.friend_history_reader import FriendHistoryReader
    from memory.vector_memory import VectorMemory
    import memory.vector_memory as vm_module
    stages = []
    monkeypatch.setattr(vm_module, "_get_embedding", lambda: pytest.fail("Profile reading must not load embedding model"))
    monkeypatch.setattr(module, "VectorMemory", lambda fid: VectorMemory(fid, persist_dir=str(tmp_path / "vector")))
    from memory.person_model import empty_model
    data = empty_model()
    data["person_profile"] = {"summary":{"statement":"测试画像","judgment_type":"明确事实","confidence":"高","evidence_ids":["e1"]}}
    data["evidence"] = [{"id":"e1","source_id":"fixture:1","time":"","sender":"friend","quote":"最近在学习摄影"}]
    monkeypatch.setattr(module, "LLMClient", lambda: SimpleNamespace(chat=lambda *a, **kw: json.dumps(data)))
    path = tmp_path / "fixture.jsonl"
    path.write_text(json.dumps({"sender": "friend", "text": "最近在学习摄影"}, ensure_ascii=False), encoding="utf-8")
    builder = module.ProfileBuilder("fixture", "测试朋友", progress=lambda stage, text: stages.append(stage))
    builder._profile_path = str(tmp_path / "profile.json")
    builder._history_reader = FriendHistoryReader("fixture", str(tmp_path))
    assert builder.update_profile().summary == "测试画像"
    assert stages == ["open_memory", "read_history", "read_memory", "prepare", "model", "validate", "save"]
