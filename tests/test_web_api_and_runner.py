"""Track 3 contracts: isolated storage/providers, no real sends or model calls."""
import asyncio
import io
import json
from pathlib import Path
import queue
import sys
import threading
import time
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from desktop import data, worker
from desktop.tasks import MultiTaskHub, TaskManager
from desktop.web_server import Backend, create_app


class Process:
    def __init__(self):
        self.stdin, self.stdout = io.StringIO(), io.StringIO()
        self.code = None

    def poll(self):
        return self.code

    def kill(self):
        self.code = -9

    def wait(self, timeout=None):
        self.code = 0 if self.code is None else self.code
        return self.code


@pytest.fixture
def api(tmp_path, monkeypatch):
    for key in list(__import__("os").environ):
        if key.startswith("LLM_") or key.endswith("_API_KEY"):
            monkeypatch.delenv(key, raising=False)
    history = tmp_path / "storage/history/demo.jsonl"
    history.parent.mkdir(parents=True)
    history.write_text(json.dumps({"time": "2026-01-01 12:00:00", "sender": "friend", "text": "测试消息"}, ensure_ascii=False) + "\n", encoding="utf-8")
    data.write_json_atomic(str(tmp_path / "storage/name_map.json"), {"测试好友": "demo"})
    data.write_json_atomic(str(tmp_path / "storage/personal/my_style.json"), {"summary": "现在", "message_count": 1})
    data.write_json_atomic(str(tmp_path / "storage/personal/my_style.json.previous.json"), {"summary": "以前", "message_count": 1})
    (tmp_path / ".env").write_text("LLM_CHAT_API_KEY=fixture-private-secret\nLLM_CHAT_MODEL=fixture-model\n", encoding="utf-8")
    web = tmp_path / "desktop/web"
    (web / "views").mkdir(parents=True)
    for name in ("index.html", "styles.css", "app.js", "api.js", "views/inbox.js"):
        (web / name).write_text("fixture asset", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "wechat.window", NS(WeChatWindow=lambda: NS(get_health=lambda **_: {"connected": True})))
    from memory import vector_memory
    monkeypatch.setattr(vector_memory, "VectorMemory", lambda *a, **k: NS(
        list_all=lambda **_: [{"id": "m1", "text": "记忆", "metadata": {}}], search=lambda *a, **k: [], delete=lambda _: None))
    from knowledge.base import PersonalKnowledgeBase
    monkeypatch.setattr(PersonalKnowledgeBase, "search", lambda *a, **k: [])
    requests = []
    def fake_start(manager, operation, **options):
        if manager.busy:
            raise RuntimeError("槽位忙碌")
        manager.process = Process()
        requests.append((operation, options))
        if operation == "agent":
            manager.events.put(("event", {"kind": "agent_state", "state": "RUNNING"}))
            return
        if operation in ("try_draft", "retry_draft", "replay_draft"):
            event = {"kind": "draft_result", "drafts": {"草稿": {"reply": "新草稿", "needs_context": False}, "actual": "真实回复"}}
        elif operation == "send_draft":
            event = {"kind": "draft_sent", "ok": True, "status": "sent", "error": ""}
        elif operation == "test_llm":
            event = {"kind": "llm_result", "ok": True, "latency_ms": 1.5, "error": ""}
        else:
            event = {"kind": "result", "message_count": 1}
        manager.events.put(("event", event))
        manager.events.put(("exit", 0))
    monkeypatch.setattr(TaskManager, "start", fake_start)
    app = create_app(tmp_path)
    backend = app.state.backend
    backend.add_inbox({"id": "item", "friend_id": "demo", "friend_name": "测试好友", "incoming": "测试消息", "reply": "草稿", "status": "pending"})
    with TestClient(app) as client:
        yield client, backend, requests


GET_ROUTES = [
    ("/api/bootstrap", {"agent", "health", "contacts_count", "pending_inbox", "tasks", "preferences", "policy"}),
    ("/api/health", {"wechat", "models", "calibration", "storage"}),
    ("/api/agent/state", {"running", "state", "auto_send", "interval", "started_at", "active_contact", "scan_cycles", "received", "replied", "avg_latency_ms", "last_pipeline", "goal"}),
    ("/api/inbox", {"items", "counts"}), ("/api/contacts", {"contacts"}),
    ("/api/contacts/demo/history", {"rows", "total", "page", "total_pages", "invalid"}),
    ("/api/contacts/demo/profile", {"exists", "version", "rendered", "raw", "updated_time", "claims", "reviews", "evidence"}),
    ("/api/contacts/demo/evidence/context?quote=测试消息", {"found", "context"}),
    ("/api/contacts/demo/policy", {"mode"}), ("/api/contacts/demo/meta", set()),
    ("/api/contacts/demo/memories", {"memories", "count"}),
    ("/api/personal", {"identity", "style", "style_text", "prompt_preview", "has_previous"}),
    ("/api/knowledge", {"documents", "policy", "source_dir"}),
    ("/api/settings", {"local", "models", "policy", "providers"}),
    ("/api/tasks", {"tasks", "active", "logs"}),
]


@pytest.mark.parametrize("path,keys", GET_ROUTES)
def test_get_route_contracts(api, path, keys):
    client, backend, _ = api
    response = client.get(path)
    assert response.status_code == 200, response.text
    assert keys <= response.json().keys()
    assert "fixture-private-secret" not in response.text


MUTATIONS = [
    ("post", "/api/health/test-llm", {"task": "chat"}, {"ok", "task", "provider", "model", "latency_ms", "error"}),
    ("post", "/api/agent/start", {"send": False, "interval": 2}, {"ok", "agent"}),
    ("post", "/api/agent/stop", {}, {"ok"}), ("post", "/api/agent/force-stop", {}, {"ok"}),
    ("post", "/api/calibrate", {}, {"ok"}),
    ("patch", "/api/inbox/item", {"reply": "修改", "handled": True}, {"ok", "item"}),
    ("post", "/api/inbox/item/send", {}, {"ok", "item", "error"}),
    ("post", "/api/inbox/item/regenerate", {}, {"ok", "item"}),
    ("delete", "/api/inbox/item", {}, {"ok"}),
    ("post", "/api/inbox/clear-handled", {}, {"ok", "removed"}),
    ("post", "/api/contacts/demo/profile/generate", {}, {"ok"}),
    ("post", "/api/contacts/demo/evidence/review", {"statement": "爱读书", "status": "认可", "note": "测试"}, {"ok"}),
    ("post", "/api/contacts/demo/try-draft", {"incoming": "你好"}, {"ok", "draft", "inbox_item"}),
    ("post", "/api/contacts/demo/replay", {"time": "2026-01-01", "text": "测试"}, {"ok", "drafts", "actual"}),
    ("put", "/api/contacts/demo/policy", {"mode": "draft", "cooldown_seconds": 2}, {"mode"}),
    ("put", "/api/contacts/demo/meta", {"relation": "朋友", "tags": ["同学"], "notes": ["备注"]}, {"relation", "tags", "notes"}),
    ("delete", "/api/contacts/demo/memories/m1", {}, {"ok"}),
    ("post", "/api/extract", {"mode": "name", "value": "测试好友"}, {"ok"}),
    ("post", "/api/extract/batch", {}, {"ok"}),
    ("put", "/api/personal/identity", {"name": "本人", "current_status": "学生", "hobbies": ["读书"]}, {"ok"}),
    ("post", "/api/personal/style/generate", {"use_llm": False}, {"ok"}),
    ("post", "/api/personal/style/restore", {}, {"ok"}),
    ("post", "/api/knowledge/document", {"filename": "note.md", "content": "笔记"}, {"ok"}),
    ("put", "/api/knowledge/policy", {"policy": {}}, {"ok", "policy"}),
    ("post", "/api/knowledge/import", {}, {"ok"}),
    ("post", "/api/knowledge/search", {"query": "测试", "friend_id": "demo"}, {"results"}),
    ("put", "/api/settings/local", {"account_dir": "", "interval": 2}, {"ok"}),
    ("put", "/api/settings/models", {"values": {"LLM_CHAT_MODEL": "new-model"}}, {"ok", "models"}),
    ("put", "/api/settings/policy", {"policy": {"debounce_seconds": .1}}, {"ok", "policy"}),
    ("post", "/api/tasks/stop", {"slot": "draft", "force": True}, {"ok"}),
]


@pytest.mark.parametrize("method,path,body,keys", MUTATIONS)
def test_mutation_route_contracts(api, method, path, body, keys):
    client, _, _ = api
    response = client.request(method, path, json=body)
    assert response.status_code == 200, response.text
    assert keys <= response.json().keys()
    assert response.json().get("ok", True)
    assert "fixture-private-secret" not in response.text


def test_asset_routes_and_deletion(api):
    client, _, _ = api
    for path in ("/", "/styles.css", "/app.js", "/api.js", "/views/inbox.js"):
        assert client.get(path).status_code == 200
    assert client.get("/storage/profile.json").status_code == 404
    assert client.post("/api/knowledge/document", json={"filename": "x.md", "content": "one"}).status_code == 200
    assert client.request("DELETE", "/api/knowledge/document", json={"filename": "x.md"}).json() == {"ok": True}


@pytest.mark.parametrize("filename,content", [
    ("note.md", "# 中文笔记\n可以直接编辑。\n"),
    ("note.txt", "文本内容\n第二行"),
    ("note.json", '{"内容": "测试"}'),
])
def test_knowledge_returns_saved_content(api, filename, content):
    client, backend, _ = api
    assert client.post("/api/knowledge/document", json={"filename": filename, "content": content}).status_code == 200
    response = client.get("/api/knowledge")
    assert response.status_code == 200
    document = next(doc for doc in response.json()["documents"] if doc["filename"] == filename)
    assert document["content"] == content
    assert document["size"] == (backend.root / "storage/knowledge/sources" / filename).stat().st_size


def test_knowledge_content_encoding_and_size_limit(api):
    client, backend, _ = api
    source_dir = backend.root / "storage/knowledge/sources"
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir / "legacy.txt").write_bytes("中文旧编码".encode("gb18030"))
    (source_dir / "boundary.txt").write_bytes(b"x" * (512 * 1024))
    (source_dir / "large.txt").write_bytes(b"x" * (512 * 1024 + 1))
    documents = {doc["filename"]: doc for doc in client.get("/api/knowledge").json()["documents"]}
    assert documents["legacy.txt"]["content"] == "中文旧编码"
    assert len(documents["boundary.txt"]["content"]) == 512 * 1024
    assert "content" not in documents["large.txt"]


def test_agent_live_routes_and_concurrent_jobs(api):
    client, backend, requests = api
    assert client.post("/api/agent/start", json={"send": False}).status_code == 200
    for path in ("pause", "resume"):
        assert client.post("/api/agent/" + path).json() == {"ok": True}
    assert client.post("/api/agent/goal", json={"friend_id": "demo", "goal": "约时间", "once": False}).status_code == 200
    assert client.post("/api/extract", json={"mode": "wxid", "value": "wxid_demo"}).status_code == 200
    assert client.post("/api/contacts/demo/try-draft", json={"incoming": "你好"}).status_code == 200
    assert backend.hub["agent"].busy
    commands = backend.hub["agent"].process.stdin.getvalue()
    assert "pause\nresume\nset_goal:" in commands
    assert client.post("/api/agent/start", json={}).status_code == 409
    assert client.post("/api/calibrate").status_code == 409
    assert client.post("/api/extract", json={"mode": "current"}).status_code == 409


@pytest.mark.parametrize("method,path,body", [
    ("put", "/api/settings/models", {"values": {"LLM_CHAT_API_KEY": "secret\nINJECT=yes"}}),
    ("put", "/api/settings/models", {"values": {"LLM_CHAT_TEMPERATURE": "nan"}}),
    ("put", "/api/settings/models", {"values": {"LLM_CHAT_BASE_URL": "https://secret:pass@host/"}}),
    ("put", "/api/settings/models", {"values": {"UNSUPPORTED": "x"}}),
    ("put", "/api/settings/local", {"interval": 0}),
    ("put", "/api/contacts/demo/policy", {"mode": "oops"}),
    ("put", "/api/contacts/demo/meta", {"tags": "bad"}),
    ("post", "/api/knowledge/document", {"filename": "../../.env", "content": "overwrite"}),
    ("post", "/api/extract", {"mode": "name"}),
    ("post", "/api/health/test-llm", {"task": "bad"}),
    ("post", "/api/tasks/stop", {"slot": "bad"}),
])
def test_invalid_inputs_do_not_write(api, method, path, body):
    client, backend, _ = api
    before = (backend.root / ".env").read_bytes()
    assert client.request(method, path, json=body).status_code == 400
    assert (backend.root / ".env").read_bytes() == before


def test_inbox_send_failure_never_marks_sent(api, monkeypatch):
    client, backend, _ = api
    monkeypatch.setattr(backend, "send_draft", lambda *a: {"ok": False, "error": "标题不一致"})
    response = client.post("/api/inbox/item/send").json()
    assert response["ok"] is False and response["item"]["status"] == "pending"
    assert not backend.item("item")["handled"]


def test_regenerate_empty_note_and_clear_handled(api):
    client, backend, requests = api
    response = client.post("/api/inbox/item/regenerate")
    assert response.status_code == 200
    assert requests[-1][0] == "retry_draft" and response.json()["item"]["reply"] == "新草稿"
    client.patch("/api/inbox/item", json={"handled": True})
    assert client.post("/api/inbox/clear-handled").json()["removed"] == 1
    assert client.get("/api/inbox").json()["counts"]["all"] == 0


def test_sse_fanout_redaction_and_disconnect(api):
    _, backend, _ = api
    app = create_app(backend.root)
    route = next(r for r in app.routes if getattr(r, "path", "") == "/api/events")
    server = app.state.backend
    async def exercise():
        response = await route.endpoint(NS(is_disconnected=lambda: asyncio.sleep(0, result=False)))
        assert response.media_type == "text/event-stream"
        iterator = response.body_iterator
        assert await anext(iterator) == ": connected\n\n"
        server.publish("log", "job", text="fixture-private-secret Bearer token-value")
        line = await anext(iterator)
        assert line.startswith("data: ") and "fixture-private-secret" not in line and "token-value" not in line
        event = json.loads(line[6:])
        assert set(event) == {"type", "slot", "data", "ts"} and event["slot"] == "job"
        await iterator.aclose()
        assert not server.subscribers
    asyncio.run(exercise())


def test_host_origin_and_credentials(api):
    client, backend, _ = api
    assert client.post("/api/agent/start", headers={"Origin": "https://evil.example"}, json={}).status_code == 403
    assert client.get("/api/settings", headers={"Host": "evil.example"}).status_code == 400
    settings = client.get("/api/settings").json()["models"]["chat"]
    assert settings["has_key"] and settings["model"] == "fixture-model"
    assert "api_key" not in settings
    subscriber = queue.Queue(maxsize=1)
    backend.subscribers.add(subscriber)
    backend.publish("log", text="first")
    backend.publish("error", text="fixture-private-secret")
    assert subscriber.qsize() == 1
    assert "fixture-private-secret" not in json.dumps(subscriber.get())


def test_multitask_hub_slots_and_serial_commands(tmp_path, monkeypatch):
    def start(manager, operation, **options):
        if manager.busy:
            raise RuntimeError("busy")
        manager.process = Process()
    monkeypatch.setattr(TaskManager, "start", start)
    hub = MultiTaskHub(tmp_path)
    for slot in hub.SLOTS:
        hub.start(slot, "test")
    assert all(hub[s].busy for s in hub.SLOTS)
    with pytest.raises(RuntimeError):
        hub.start("job", "test")
    hub.send_command("pause")
    assert hub["agent"].process.stdin.getvalue() == "pause\n"
    with pytest.raises(ValueError):
        hub.send_command("stop\ninject")
    hub.close()
    assert not any(hub[s].busy for s in hub.SLOTS)


def test_worker_live_controls_and_stop_order(monkeypatch):
    calls, emitted = [], []
    runner = NS(auto_send=True, _agent=NS(auto_send=True), pause=lambda: calls.append("pause"),
                resume=lambda: calls.append("resume"), reload_policy=lambda: calls.append("reload"),
                queue_draft=lambda **kw: calls.append(kw))
    monkeypatch.setattr(worker, "runner", runner)
    monkeypatch.setattr(worker, "emit", lambda kind, **kw: emitted.append((kind, kw)))
    monkeypatch.setattr(worker._thread, "interrupt_main", lambda: calls.append((runner.auto_send, runner._agent.auto_send)))
    worker.watch_stop(iter(['pause\n', 'resume\n', 'reload_policy\n', 'set_goal:{"friend_id":"demo","goal":"hello","once":false}\n', 'send_draft:{"friend_id":"demo","text":"draft"}\n', 'stop\n']))
    assert calls[:3] == ["pause", "resume", "reload"]
    assert calls[-1] == (False, False)
    assert runner.conversation_goal == "hello" and runner.goal_once is False
    assert emitted[:2] == [("agent_state", {"state": "PAUSED"}), ("agent_state", {"state": "RUNNING"})]
    worker.cancelled.clear()


@pytest.mark.parametrize("operation,module,attribute", [
    ("batch_extract", "tools.batch_history_collector", "main"),
    ("knowledge_import", "knowledge.base", "PersonalKnowledgeBase"),
    ("send_draft", "system.runner", "send_verified_draft"),
])
def test_new_worker_operations(monkeypatch, operation, module, attribute):
    events = []
    monkeypatch.setattr(worker, "emit", lambda kind, **kw: events.append((kind, kw)))
    def batch(argv, *, report, summary):
        assert "--no-profiles" in argv
        report("正在处理会话")
        summary.update(success=1, skipped=2, failed=0)
        return 0
    function = batch if operation == "batch_extract" else (lambda: NS(import_all=lambda: {"files": 1})) if operation == "knowledge_import" else (lambda *a: {"ok": True, "status": "sent", "error": ""})
    monkeypatch.setitem(sys.modules, module, NS(**{attribute: function}))
    worker.run({"operation": operation, "friend_id": "demo", "friend_name": "Demo", "text": "hello"})
    assert events[-1][0] in ("extract_result", "knowledge_result", "draft_sent")
    if operation == "batch_extract":
        assert events[-1][1] == {"batch": True, "success": 1, "skipped": 2, "failed": 0}


def test_worker_ready_event_switches_to_listening(monkeypatch):
    events = []
    class Runner:
        def __init__(self, **kwargs):
            self._state = NS(value="STOPPED")
        def start(self):
            self.on_event({"kind": "agent_ready", "auto_send": False, "interval": 2})
            self.on_event({"kind": "heartbeat", "scan_cycles": 1})
    monkeypatch.setitem(sys.modules, "system.runner", NS(AgentRunner=Runner))
    monkeypatch.setitem(sys.modules, "wechat.window", NS(WeChatWindow=lambda: NS(find=lambda: True)))
    monkeypatch.setattr(worker, "emit", lambda kind, **kw: events.append((kind, kw)))
    worker.run({"operation": "agent"})
    assert any(k == "stage" and v.get("stage") == "listening" for k, v in events)
    assert events[-1] == ("heartbeat", {"scan_cycles": 1})


def test_runner_startup_does_not_wait_for_sync(monkeypatch):
    from system import runner as module
    from system.runner import AgentRunner
    block, entered = threading.Event(), threading.Event()
    def sync(*a, **k):
        entered.set()
        block.wait(3)
    monkeypatch.setitem(sys.modules, "personal.style_analyzer", NS(StyleAnalyzer=lambda: NS(sync_from_storage=sync)))
    monkeypatch.setitem(sys.modules, "memory.embedding", NS(warmup_embedding_async=lambda: None))
    rect = {"left": 0, "top": 0, "width": 500, "height": 600}
    monkeypatch.setattr(module, "WeChatWindow", lambda: NS(find=lambda: True, activate=lambda: True, get_rectangle=lambda: rect))
    shared = NS()
    registry = NS(friends=None, name_mapper=object())
    service = NS(store=NS(registry=registry, friends=shared), sync_all_friend_profiles=lambda **_: None)
    monkeypatch.setattr(module, "MemoryService", lambda: service)
    monkeypatch.setattr(module, "MemoryManager", lambda: NS(friends=None, get_user_profile=lambda: {}, get_style=lambda: {}))
    monkeypatch.setattr(module, "MessageListener", lambda **_: NS())
    for name in ("UnreadDetector", "ContactSwitcher", "ChatIdentityVerifier", "IdentityResolver"):
        monkeypatch.setattr(module, name, lambda: NS(set_window_rect=lambda _: None))
    monkeypatch.setattr(module, "PersonalKnowledgeBase", lambda: NS(ensure_layout=lambda: None))
    monkeypatch.setattr(module, "TitleNameValidator", lambda: NS())
    monkeypatch.setattr(module, "ChatAgent", lambda **_: NS(set_window_rect=lambda _: None, set_wechat=lambda _: None, set_pre_send_guard=lambda _: None))
    runner = AgentRunner(auto_send=False)
    monkeypatch.setattr(runner, "reload_policy", lambda: None)
    monkeypatch.setattr(runner, "_run_loop", lambda: None)
    events = []
    runner.on_event = events.append
    started = time.perf_counter()
    try:
        runner.start()
        assert time.perf_counter() - started < 1
        assert entered.wait(1)
        assert events[-1]["kind"] == "agent_ready"
        assert runner._memory.friends is shared and runner._friend_registry.friends is shared
    finally:
        block.set()


@pytest.mark.parametrize("case", ["invalid", "ignore", "verify_failure"])
def test_unread_failures_cool_down_without_clearing_context(monkeypatch, case):
    from system.runner import AgentRunner
    runner = AgentRunner(auto_send=False)
    cleared, switched = [], []
    runner._title_validator = NS(is_auto_reply_allowed=lambda _: case != "invalid", validate=lambda _: (False, "invalid"))
    runner._friend_registry = NS(get_friend_id=lambda _: "demo")
    runner._policy = NS(effective_action=lambda *a: "ignore" if case == "ignore" else "draft")
    runner._agent = NS(clear_context=lambda: cleared.append("agent"))
    runner._memory_service = NS(clear_session=lambda: cleared.append("memory"))
    runner._switcher = NS(switch_to=lambda *a: switched.append(a))
    runner._verifier = NS(verify=lambda _: False)
    monkeypatch.setattr("system.runner.time.sleep", lambda _: None)
    assert not runner._handle_unread({"name": "Demo", "y": 20})
    assert "Demo" in runner._unread_false_positive and cleared == []
    assert len(switched) == (2 if case == "verify_failure" else 0)


def test_runner_iteration_recovers_and_refreshes_rect(monkeypatch):
    from system.runner import AgentRunner, State
    runner = AgentRunner(auto_send=False, listen_interval=.001)
    rect = {"left": 10, "top": 20}
    runner._wechat = NS(ensure_connected=lambda: True, get_rectangle=lambda: rect)
    calls, events = [], []
    for name in ("_unread_detector", "_switcher", "_verifier", "_identity", "_agent"):
        setattr(runner, name, NS(set_window_rect=lambda r, n=name: calls.append((n, r))))
    assert runner._refresh_window() and len(calls) == 5
    attempts = []
    def detect():
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("transient")
        runner._state = State.STOPPED
        return []
    runner._unread_detector.detect_unread = detect
    runner.on_event = events.append
    runner._state = State.RUNNING
    monkeypatch.setattr("system.runner.time.sleep", lambda _: None)
    runner._run_loop()
    assert len(attempts) == 2 and any(e["kind"] == "error" for e in events)


def scan_runner(monkeypatch, tmp_path, action="draft", status="generated", debounce=0):
    from system.runner import AgentRunner, State
    from listener.chat_tracker import ChatTracker
    from parser.message import Message
    runner = AgentRunner(auto_send=True)
    runner._state = State.RUNNING
    tracker = ChatTracker(cache_path=str(tmp_path / "tracker.json"))
    first = Message(sender="好友", content="第一条", x=5, y=20)
    second = Message(sender="好友", content="第二条", x=5, y=40)
    batches = iter([[first], [first, second]])
    runner._wechat = NS(activate=lambda: True)
    runner._listener = NS(chat_partner="Demo", poll_messages=lambda **_: next(batches), get_tracker=lambda: tracker)
    monkeypatch.setattr(runner, "_resolve_chat_identity", lambda _: ("demo", "Demo"))
    monkeypatch.setattr(runner, "_bind_chat_session", lambda *a: None)
    monkeypatch.setattr(runner, "_update_friend_context", lambda *a: None)
    monkeypatch.setattr(runner, "_verify_before_send", lambda _: True)
    runner._policy = NS(effective_action=lambda *a: action, get_debounce_seconds=lambda: debounce, get_outgoing_prefix=lambda: "[测试]")
    runner._memory = NS(get_style=lambda: {})
    calls, after = [], []
    runner._memory_service = NS(store=NS(save_incoming_messages=lambda *a: None),
        gather_reply_context=lambda *a, **k: {"history_context": [], "memories": ["记忆"], "knowledge": [{"text": "知识"}], "profile_text": "画像", "style_context": {}},
        submit_extract=lambda *a: None)
    def process(message, **kwargs):
        calls.append((message, kwargs, runner._agent.auto_send))
        return {"reply": "好", "status": status, "guard_reason": "test", "timings_ms": {"llm_ms": 10}, "model_used": "fake"}
    runner._agent = NS(process_message=process, sender=NS(outgoing_prefix=""))
    monkeypatch.setattr(runner, "_after_reply", lambda *args: after.append(args[0]))
    return runner, tracker, calls, after


@pytest.mark.parametrize("action,status", [("draft", "generated"), ("auto", "sent"), ("ignore", "generated"), ("draft", "blocked"), ("draft", "skipped")])
def test_runner_first_visit_policy_and_terminal(monkeypatch, tmp_path, action, status):
    runner, tracker, calls, after = scan_runner(monkeypatch, tmp_path, action, status)
    events = []
    runner.on_event = events.append
    assert runner._scan_chat(expected_name="Demo")
    assert not tracker._get_state("demo")["pending"]
    if action == "ignore":
        assert calls == []
    else:
        assert calls[0][2] == (action == "auto")
        assert after[0]["policy_action"] == action and after[0]["memories_used"] == ["记忆"]
        assert {e["stage"] for e in events if e["kind"] == "pipeline_stage"} == {"ocr", "context", "llm", "guard", "send"}


def test_runner_burst_merges_before_llm(monkeypatch, tmp_path):
    runner, _, calls, _ = scan_runner(monkeypatch, tmp_path, debounce=.01)
    assert runner._scan_chat(expected_name="Demo")
    assert len(calls) == 1 and "第一条" in calls[0][0].content and "第二条" in calls[0][0].content
    assert runner._agent.sender.outgoing_prefix == "[测试]"


def test_burst_excludes_messages_already_answered_manually(monkeypatch, tmp_path):
    from parser.message import Message
    runner, _, calls, _ = scan_runner(monkeypatch, tmp_path, debounce=.01)
    first = Message(sender="好友", content="第一条", x=5, y=20)
    mine = Message(sender="me", content="已手动回复", x=100, y=30)
    second = Message(sender="好友", content="第二条", x=5, y=40)
    batches = iter([[first], [first, mine, second]])
    runner._listener.poll_messages = lambda **_: next(batches)
    assert runner._scan_chat(expected_name="Demo")
    assert calls[0][0].content == "第二条"


def test_post_reply_style_is_background_and_preview_is_not_persisted(monkeypatch):
    from system.runner import AgentRunner
    from parser.message import Message
    runner = AgentRunner(auto_send=False)
    block, entered = threading.Event(), threading.Event()
    persisted = []
    def update(*a):
        entered.set()
        block.wait(3)
    monkeypatch.setitem(sys.modules, "personal.style_analyzer", NS(StyleAnalyzer=lambda: NS(update_style=update)))
    runner._memory_service = NS(store=NS(save_reply=lambda *a: persisted.append(a), append_audit_log=lambda *a: None))
    runner._listener = NS(_dedup=NS(add=lambda _: None))
    message = Message(sender="好友", content="消息", x=0, y=0)
    runner._after_reply({"status": "generated", "reply": "预览"}, "Demo", "demo", message)
    assert persisted == [] and not entered.is_set()
    try:
        started = time.perf_counter()
        runner._after_reply({"status": "sent", "reply": "真实"}, "Demo", "demo", message)
        assert time.perf_counter() - started < .5
        assert entered.wait(1) and persisted == [("demo", "真实")]
    finally:
        block.set()
        runner._background.shutdown(wait=True)


@pytest.mark.parametrize("identity_ok,guard_ok", [(False, True), (True, False), (True, True)])
def test_verified_draft_gates_and_history(tmp_path, monkeypatch, identity_ok, guard_ok):
    from system.runner import _send_verified
    sent, saved = [], []
    monkeypatch.setitem(sys.modules, "agent.reply_guard", NS(ReplyGuard=lambda: NS(check=lambda _: (guard_ok, "blocked"))))
    sender = NS(set_wechat=lambda _: None, set_window_rect=lambda _: None, set_pre_send_guard=lambda _: None,
                send=lambda text, **_: sent.append(text) or True)
    monkeypatch.setitem(sys.modules, "wechat.sender", NS(WeChatSender=lambda: sender))
    monkeypatch.setitem(sys.modules, "history.storage", NS(HistoryStorage=lambda _: NS(save=lambda rows: saved.extend(rows))))
    result = _send_verified("demo", "Demo", "草稿", str(tmp_path), verifier=lambda _: identity_ok, wechat=NS(get_rectangle=lambda: {}))
    assert result["ok"] == (identity_ok and guard_ok)
    assert bool(sent) == bool(saved) == result["ok"]
    assert set(result) == {"ok", "status", "error"}


def test_message_handler_switch_passes_full_context(monkeypatch):
    from system.message_handler import MessageHandler
    handler = MessageHandler.__new__(MessageHandler)
    cleared, calls = [], []
    handler.agent = NS(clear_context=lambda: cleared.append("agent"), set_friend_info=lambda *a: None,
                       process_message=lambda message, **kw: calls.append(kw) or {"reply": "hello"})
    handler._memory_service = NS(clear_session=lambda: cleared.append("memory"), bind_friend=lambda *a: None,
        gather_reply_context=lambda *a, **k: {"history_context": ["history"], "profile_text": "profile", "style_context": {"x": 1}},
        submit_extract=lambda *a: None)
    handler._knowledge = None
    for friend in ("one", "one", "two"):
        handler.handle({"friend_id": friend, "friend_name": friend, "text": "hi"})
    assert cleared == ["agent", "memory", "agent", "memory"]
    assert calls[-1]["history_context"] == ["history"] and calls[-1]["profile_text"] == "profile" and calls[-1]["style_context"] == {"x": 1}


def test_pre_send_rechecks_state_policy_and_exact_title():
    from system.runner import AgentRunner, State
    runner = AgentRunner(auto_send=True)
    runner._state = State.RUNNING
    runner._friend_ctx = NS(friend_id="demo")
    runner._wechat = NS(activate=lambda: True, get_rectangle=lambda: {})
    runner._verifier = NS(set_window_rect=lambda _: None)
    runner._listener = NS(refresh_chat_partner=lambda **_: "Demo")
    assert runner._auto_send_guard("Demo")
    assert not runner._auto_send_guard("Demo工作")
    runner._state = State.PAUSED
    assert not runner._auto_send_guard("Demo")
    runner._state = State.RUNNING
    runner._policy = NS(effective_action=lambda *a: "ignore")
    assert not runner._auto_send_guard("Demo")
    runner._policy = NS(effective_action=lambda *a: "auto")
    runner._stop_requested = True
    assert not runner._auto_send_guard("Demo")


def test_context_fallback_when_parallel_helper_absent():
    from system.runner import gather_context
    calls = []
    service = NS(get_chat_history=lambda *a, **kw: calls.append(kw["limit"]) or [],
                 retrieve_and_rank=lambda *a, **kw: ["memory"], get_profile_text=lambda *a: "profile",
                 get_style_context=lambda **kw: {"voice": True})
    result = gather_context(service, "demo", "Demo", "query", NS(search=lambda *a, **k: ["knowledge"]))
    assert calls == [20, 40] and result["memories"] == ["memory"] and result["knowledge"] == ["knowledge"]


def test_runner_draft_queue_serializes_on_loop_thread(monkeypatch):
    from system.runner import AgentRunner, State
    runner = AgentRunner(auto_send=False)
    runner._state = State.PAUSED
    calls, events = [], []
    monkeypatch.setattr(runner, "send_draft_text", lambda *a: calls.append(threading.get_ident()) or {"ok": True, "status": "sent", "error": ""})
    runner.on_event = events.append
    runner.queue_draft(friend_id="demo", friend_name="Demo", text="draft", request_id="req")
    assert calls == []
    runner._drain_commands()
    assert calls == [threading.get_ident()] and events[-1]["request_id"] == "req"


def test_model_env_override_and_extended_validation(tmp_path, monkeypatch):
    from llm.config import _dotenv_values
    for key in list(__import__("os").environ):
        if key.startswith(("LLM_", "DEEPSEEK_")) or key.endswith("_API_KEY"):
            monkeypatch.delenv(key, raising=False)
    path = tmp_path / ".env"
    data.save_models(path, {"LLM_CHAT_API_KEY": "secret", "LLM_CHAT_MODEL": "disk-model", "LLM_CHAT_MAX_TOKENS": 123.0, "LLM_TIMEOUT": 12.0, "LLM_CHAT_TEMPERATURE": .2, "LLM_GATEWAY_TOKEN": "token"})
    settings = data.get_model_settings_summary(tmp_path)["chat"]
    assert settings["has_key"] and settings["max_tokens"] == 123 and settings["timeout"] == 12
    assert not settings["env_override"]
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unused-fallback")
    assert not data.get_model_settings_summary(tmp_path)["chat"]["env_override"]
    data.save_models(path, {"LLM_PROFILE_TIMEOUT": 180})
    assert data.get_model_settings_summary(tmp_path)["profile"]["timeout"] == 180
    assert "LLM_TIMEOUT=12\n" in path.read_text()
    monkeypatch.setenv("LLM_CHAT_MODEL", "os-model")
    assert data.get_model_settings_summary(tmp_path)["chat"]["env_override"]
    assert data.get_model_settings_summary(tmp_path)["chat"]["model"] == "os-model"
    monkeypatch.setitem(_dotenv_values, "LLM_CHAT_MODEL", "os-model")
    assert data.get_model_settings_summary(tmp_path)["chat"]["model"] == "disk-model"


def test_history_recycle_and_duplicate_visibility(api, tmp_path):
    client, backend, _ = api
    storage = tmp_path / "storage"
    demo = storage / "history/demo.jsonl"
    original = demo.read_bytes()
    (storage / "history/old.jsonl").write_bytes(original)
    for name in ("demo", "old"):
        data.write_json_atomic(str(storage / f"history_meta/{name}.json"),
                               dict(wxid="wxid_test", message_count=1, display_name=name))
    client.put("/api/contacts/demo/meta", json={"relation": "新朋友"})
    current = client.get("/api/contacts").json()["contacts"][0]
    assert current["id"] == "demo" and current["duplicates"][0]["id"] == "old"
    url = "/api/contacts/demo/history"
    def move(**changes):
        return client.request("DELETE", url, json={**dict(confirm_id="demo", version=current["history_version"]), **changes})
    assert move(confirm_id="old").status_code == 400
    assert move(version="stale").status_code == 409
    backend.hub["draft"].process = Process()
    assert move().status_code == 409
    backend.hub["draft"].release()
    assert demo.read_bytes() == original
    moved = move()
    assert moved.status_code == 200 and not demo.exists()
    remaining = client.get("/api/contacts").json()["contacts"]
    assert len(remaining) == 1 and remaining[0]["id"] == "old" and not remaining[0]["duplicates"]
    entry, = client.get("/api/history-trash").json()["items"]
    assert entry["friend_id"] == "demo" and entry["trash_id"] == moved.json()["trash_id"]
    restored = client.post(f"/api/history-trash/{entry['trash_id']}/restore")
    assert restored.status_code == 200 and demo.read_bytes() == original
    assert client.get("/api/contacts/demo/meta").json()["relation"] == "新朋友"
    assert not client.get("/api/history-trash").json()["items"]


def test_saved_relation_in_draft_tracks_stable_id(api, tmp_path, monkeypatch):
    from desktop import drafts
    from llm.client import LLMClient
    from memory.friend import FriendMemory
    from memory.memory_store import MemoryStore
    from system.runner import AgentRunner
    store = MemoryStore.__new__(MemoryStore)
    store.friends = FriendMemory(str(tmp_path / "storage/friends.json"))
    client, _, _ = api
    result = client.put("/api/contacts/demo/meta", json={"relation": "画室同学", "notes": " 约在周二 \n\n喜欢水彩"})
    assert result.json()["notes"] == ["约在周二", "喜欢水彩"]
    assert not data.get_friend_meta(tmp_path, "second", "测试好友")
    data.save_friend_meta(tmp_path, "测试好友", "second", {"notes": ["另一个人的私事"]})
    calls = []
    def fake_chat(self, prompt, **kwargs):
        calls.append(prompt)
        return '{"reply":"收到","needs_context":false}'
    monkeypatch.setattr(LLMClient, "chat", fake_chat)
    drafts.generate(dict(operation="try_draft", friend_id="demo", friend_name="改名后的好友", incoming="你好"), tmp_path)
    assert all(t in calls[0] for t in ("画室同学", "约在周二", "喜欢水彩"))
    assert "另一个人的私事" not in calls[0]
    updates = []
    runner = AgentRunner.__new__(AgentRunner)
    runner._memory = NS()
    runner._memory_service = NS(store=store)
    runner._agent = NS(set_friend_info=lambda name, info: updates.append(info))
    runner._update_friend_context("新备注", {}, "demo")
    assert updates[-1]["notes"] == result.json()["notes"]
    client.put("/api/contacts/demo/meta", json={"relation": "新关系"})
    runner._update_friend_context("新备注", {}, "demo")
    assert updates[-1]["relation"] == "新关系"
    runner._update_friend_context("测试好友", {}, "unrelated")
    assert not updates[-1]
    assert client.post("/api/tasks/stop", json={"slot":"job", "task_id":"stale"}).status_code == 409


def test_real_http_sse_loopback(api):
    import httpx
    import socket
    import uvicorn
    client, backend, _ = api
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    port = sock.getsockname()[1]
    # Existing TestClient already owns this backend's lifespan.
    server = uvicorn.Server(uvicorn.Config(client.app, host="127.0.0.1", port=port, lifespan="off", log_level="error"))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            time.sleep(.02)
        assert server.started
        with httpx.Client(trust_env=False, timeout=5) as http:
            assert http.get(f"http://127.0.0.1:{port}/api/tasks").status_code == 200
            with http.stream("GET", f"http://127.0.0.1:{port}/api/events") as response:
                assert response.headers["content-type"].startswith("text/event-stream")
                lines = response.iter_lines()
                assert next(lines) == ": connected"
                backend.publish("heartbeat", "agent", state="PAUSED", scan_cycles=2)
                for line in lines:
                    if line.startswith("data: "):
                        event = json.loads(line[6:])
                        assert event["type"] == "heartbeat" and event["data"]["scan_cycles"] == 2
                        break
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
    assert not thread.is_alive()


def test_launcher_flags_and_loopback_port_file(tmp_path, monkeypatch):
    import gui
    import uvicorn
    from desktop import web_server
    calls = []
    monkeypatch.setattr(gui.sys, "platform", "linux")
    monkeypatch.setattr(web_server, "run_web_app", lambda root, **kw: calls.append(kw))
    gui.main(["--web-only", "--port", "8123"])
    assert calls == [{"port": 8123, "open_browser": False}]
    monkeypatch.setitem(sys.modules, "desktop.app", NS(DesktopApp=lambda: NS(mainloop=lambda: calls.append("legacy"))))
    gui.main(["--legacy-tk"])
    assert calls[-1] == "legacy"


def test_server_binds_loopback_and_cleans_port_record(tmp_path, monkeypatch):
    import uvicorn
    from desktop.web_server import run_web_app
    seen = []
    class Server:
        def __init__(self, config):
            assert config.host == "127.0.0.1"
        def run(self, sockets):
            address, port = sockets[0].getsockname()
            record = data.read_json(tmp_path / "storage/web_ui_port.json")
            assert address == "127.0.0.1" and record["port"] == port and port > 0
            seen.append(record["url"])
    monkeypatch.setattr(uvicorn, "Server", Server)
    run_web_app(tmp_path, open_browser=False)
    assert seen and not (tmp_path / "storage/web_ui_port.json").exists()


def test_active_agent_verified_send_correlation(api):
    from concurrent.futures import ThreadPoolExecutor
    client, backend, _ = api
    client.post("/api/agent/start", json={"send": False})
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(client.post, "/api/inbox/item/send", json={"text": "经过确认"})
        deadline = time.monotonic() + 3
        while not backend.command_waiters and time.monotonic() < deadline:
            time.sleep(.01)
        assert backend.command_waiters
        assert client.post("/api/inbox/item/send").status_code == 409
        request_id = next(iter(backend.command_waiters))
        backend.hub["agent"].events.put(("event", {"kind": "draft_sent", "request_id": request_id, "ok": True, "status": "sent", "error": ""}))
        response = future.result(timeout=3).json()
        assert response["ok"] and response["item"]["status"] == "sent"
        assert response["item"]["reply"] == "经过确认" and not backend.sending


def test_late_send_result_updates_inbox_after_http_timeout(api):
    _, backend, _ = api
    pending = {"event": threading.Event(), "result": None, "item_id": "item", "text": "迟到结果", "timed_out": True}
    backend.command_waiters["late"] = pending
    backend.sending.add("item")
    backend.handle_event("agent", "event", {"kind": "draft_sent", "request_id": "late", "ok": True, "status": "sent", "error": ""})
    assert backend.item("item")["status"] == "sent"
    assert pending["event"].is_set() and not backend.command_waiters and not backend.sending


def test_failed_task_releases_only_its_slot_and_persists_error(tmp_path, monkeypatch):
    backend = Backend(tmp_path)
    backend.active["job"] = task = {"id": "job-id", "status": "running", "slot": "job", "operation": "extract"}
    backend.tasks.append(task)
    backend.waiters["job-id"] = {"event": threading.Event(), "result": None, "error": ""}
    backend.hub["job"].process = Process()
    backend.hub["agent"].process = Process()
    backend.handle_event("job", "event", {"kind": "error", "text": "failed"})
    backend.handle_event("job", "exit", 1)
    assert backend.active["job"] is None and not backend.hub["job"].busy
    assert backend.hub["agent"].busy and task["status"] == "failed"
    assert data.get_tasks_history(tmp_path)[-1]["exit_code"] == 1
    backend.close()
