"""Loopback desktop API and bounded SSE fan-out; heavy services load on demand."""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import urlsplit
import uuid
import webbrowser

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from desktop import data
from desktop.data import ROOT
from desktop.tasks import MultiTaskHub
from desktop.history_management import delete_history, restore_history, list_deleted_history


def now():
    return datetime.now(timezone.utc).isoformat()


class FallbackPolicy:
    """Conservative storage adapter for isolated Track 3 installations."""
    def __init__(self, storage_dir):
        self.path = Path(storage_dir) / "contact_policies.json"

    def load(self):
        return data.read_json(self.path, {"contacts": {}, "outgoing_prefix": "[自动回复]:", "debounce_seconds": .5})

    def save(self, value):
        if not isinstance(value, dict):
            raise ValueError("策略必须为对象")
        data.write_json_atomic(str(self.path), value)
        return value

    def get_contact_policy(self, friend_id, friend_name=""):
        return self.load().get("contacts", {}).get(friend_id, {"mode": "inherit"})

    def set_contact_policy(self, friend_id, mode, cooldown_seconds=None, notes=None):
        if mode not in ("inherit", "auto", "draft", "ignore"):
            raise ValueError("无效联系人策略")
        value = self.load()
        contact = {**self.get_contact_policy(friend_id), "mode": mode}
        if cooldown_seconds is not None:
            if not 0 <= float(cooldown_seconds) <= 86400:
                raise ValueError("冷却时间无效")
            contact["cooldown_seconds"] = float(cooldown_seconds)
        if notes is not None:
            contact["notes"] = str(notes)
        value.setdefault("contacts", {})[friend_id] = contact
        self.save(value)
        return contact


def policy_store(root):
    try:
        from context.contact_policy import ContactPolicyStore
    except ImportError:
        ContactPolicyStore = FallbackPolicy
    return ContactPolicyStore(storage_dir=str(Path(root) / "storage"))


class Backend:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.hub = MultiTaskHub(self.root)
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.thread = None
        self.subscribers = set()
        self.logs = deque(maxlen=500)
        self.tasks = data.get_tasks_history(self.root)
        for task in self.tasks:
            if task.get("status") in ("running", "stopping"):
                task.update(status="interrupted", finished_at=now())
        self.active = dict.fromkeys(self.hub.SLOTS)
        self.waiters, self.command_waiters = {}, {}
        self.sending = set()
        self.contact_choices = {}
        self.agent = dict(running=False, state="STOPPED", auto_send=False, interval=2.0,
                          started_at=None, active_contact="", scan_cycles=0, received=0, replied=0,
                          scan_status="", scan_text="", source="", last_scan_at=None,
                          visible_count=0, unread_count=0, heartbeat_at=None,
                          avg_latency_ms=0.0, last_pipeline=None,
                          goal={"friend_id": "", "text": "", "once": True})
        self.latencies = deque(maxlen=100)

    def clean(self, value):
        env = {**data.read_env(self.root / ".env"), **os.environ}
        secrets = sorted({v for k, v in env.items() if v and any(x in k.upper() for x in ("API_KEY", "TOKEN", "SECRET", "PASSWORD"))}, key=len, reverse=True)
        def scrub(item):
            if isinstance(item, dict):
                return {k: "[已隐藏]" if any(x in k.upper() for x in ("API_KEY", "GATEWAY_TOKEN", "PASSWORD", "SECRET")) else scrub(v) for k, v in item.items()}
            if isinstance(item, (list, tuple)):
                return [scrub(v) for v in item]
            if isinstance(item, str):
                for secret in secrets:
                    item = item.replace(secret, "[已隐藏]")
                return re.sub(r"(?i)(Bearer\s+)[^\s\"']+", r"\1[已隐藏]", item)
            return item
        return scrub(value)

    def start_pump(self):
        with self.lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self._pump, name="desktop-events", daemon=True)
                self.thread.start()

    def publish(self, kind, slot="agent", **payload):
        event = self.clean({"type": kind, "slot": slot, "data": payload, "ts": now()})
        with self.lock:
            if kind in ("log", "error"):
                self.logs.append(event)
            for subscriber in tuple(self.subscribers):
                try:
                    subscriber.put_nowait(event)
                except queue.Full:
                    try:
                        subscriber.get_nowait()
                    except queue.Empty:
                        pass
                    subscriber.put_nowait(event)
        return event

    def start_task(self, slot, operation, **options):
        self.start_pump()
        with self.lock:
            exclusive = operation in ("calibrate", "batch_extract", "send_draft") or operation == "extract" and not (options.get("name") or options.get("wxid"))
            if exclusive and self.hub["agent"].busy:
                raise HTTPException(409, "此操作需要独占微信窗口，请先停止监听")
            if exclusive and any(t and t.get("exclusive") for t in self.active.values()):
                raise HTTPException(409, "另一个任务正在操作微信窗口")
            if slot == "agent" and any(t and t.get("exclusive") for t in self.active.values()):
                raise HTTPException(409, "请等待微信窗口任务完成")
            task = {"id": uuid.uuid4().hex, "slot": slot, "operation": operation, "exclusive": exclusive,
                    "status": "running", "started_at": now(), "finished_at": None}
            if operation == "friend_profile":
                task["friend_id"] = options["friend_id"]
            if operation == "personal_profile":
                task["use_llm"] = options.get("use_llm", True)
            try:
                self.hub.start(slot, operation, **options)
            except RuntimeError as exc:
                raise HTTPException(409, str(exc)) from exc
            self.active[slot] = task
            if operation in ("extract", "batch_extract"):
                self.contact_choices.clear()
            self.tasks.append(task)
            self.tasks = self.tasks[-200:]
            self.waiters[task["id"]] = {"event": threading.Event(), "result": None, "error": ""}
            data.save_tasks_history(self.root, self.tasks)
            self.publish("task_updated", slot, task=task)
            return task

    def wait_task(self, task, timeout=90):
        waiter = self.waiters[task["id"]]
        if not waiter["event"].wait(timeout):
            raise HTTPException(504, "任务仍在执行，请查看任务列表；请勿重复发送")
        with self.lock:
            self.waiters.pop(task["id"], None)
        if waiter["error"]:
            raise HTTPException(400, waiter["error"])
        return waiter["result"] or {}

    def _pump(self):
        while not self.closed.wait(.03):
            for slot, manager in self.hub.slots.items():
                for _ in range(200):
                    try:
                        kind, payload = manager.events.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        with self.lock:
                            self.handle_event(slot, kind, payload)
                    except Exception as exc:
                        self.publish("error", slot, text=f"{type(exc).__name__}: 更新任务状态失败")

    def handle_event(self, slot, kind, payload):
        task = self.active[slot]
        waiter = self.waiters.get(task["id"]) if task else None
        if kind == "exit":
            if task:
                task.update(status="completed" if payload == 0 else "cancelled" if payload == 130 or task.get("status") == "stopping" else "failed", finished_at=now(), exit_code=payload)
                if waiter and payload and not waiter["error"]:
                    waiter["error"] = "任务已停止" if task["status"] == "cancelled" else "任务执行失败"
                if task["status"] == "failed" and not task.get("error"):
                    task["error"] = f"任务在「{task.get('stage_text', '启动')}」阶段退出，退出码 {payload}"
                self.publish("task_updated", slot, task=task)
            self.hub[slot].release()
            self.active[slot] = None
            if slot == "agent":
                self.agent.update(running=False, state="STOPPED", auto_send=False,
                                  scan_status="stopped", scan_text=(task or {}).get("error", "监听已停止"))
                self.publish("agent_state", slot, **self.agent)
                for pending in self.command_waiters.values():
                    if not pending["event"].is_set():
                        pending["result"] = {"ok": False, "status": "failed", "error": "监听已停止，草稿未确认发送"}
                        pending["event"].set()
            data.save_tasks_history(self.root, self.tasks)
            if waiter:
                waiter["event"].set()
            if len(self.waiters) > 250:
                for key in list(self.waiters):
                    if self.waiters[key]["event"].is_set():
                        self.waiters.pop(key)
                        break
            return
        if kind == "log":
            self.publish("log", slot, text=payload)
            return
        event = dict(payload)
        event_kind = event.pop("kind", "log")
        if task and event_kind == "stage":
            task.update(stage=event.get("stage", ""), stage_text=self.clean(event.get("text", "")),
                        stage_started_at=now(), limit_seconds=event.get("limit_seconds"))
            if slot == "agent":
                self.agent["scan_text"] = task["stage_text"]
        if task and event_kind == "stage_done":
            stages = task.setdefault("stages", [])
            stages.append(self.clean({k: event[k] for k in ("stage", "text", "seconds") if k in event}))
            del stages[:-100]
        if task and event_kind in ("result", "extract_result") and task["operation"] in ("extract", "batch_extract"):
            task["result"] = self.clean({k: event[k] for k in (
                "display_name", "friend_id", "message_count", "time_start", "time_end",
                "batch", "success", "skipped", "failed") if k in event})
        if task and event_kind in ("personal_result", "profile_result"):
            task["result"] = self.clean({k: event[k] for k in ("text", "mode", "message_count", "coverage") if k in event})
        if event_kind == "error" and waiter:
            waiter["error"] = self.clean(event.get("text", "任务执行失败"))
            if slot != "agent" or self.agent["state"] == "STARTING":
                task["error"] = waiter["error"]
            if task["operation"] == "extract" and event.get("candidates"):
                self.contact_choices = {task["id"]: self.clean(event["candidates"][:10])}
        if event_kind in ("result", "draft_result", "draft_sent", "llm_result", "knowledge_result") and waiter:
            waiter["result"] = event
        if event_kind == "draft_sent":
            if waiter and waiter.get("inbox_item_id"):
                if event.get("ok"):
                    self.update_item(waiter["inbox_item_id"], {"reply": waiter["draft_text"], "status": "sent", "handled": True})
                self.sending.discard(waiter["inbox_item_id"])
            pending = self.command_waiters.get(event.get("request_id"))
            if pending:
                pending["result"] = event
                if event.get("ok"):
                    self.update_item(pending["item_id"], {"reply": pending["text"], "status": "sent", "handled": True})
                self.sending.discard(pending["item_id"])
                pending["event"].set()
                if pending.get("timed_out"):
                    self.command_waiters.pop(event.get("request_id"), None)
        if event_kind in ("agent_state", "heartbeat"):
            self.agent.update({k: v for k, v in event.items() if k in self.agent})
            self.agent["running"] = self.agent["state"] != "STOPPED"
            if event_kind == "heartbeat":
                self.agent["heartbeat_at"] = event["heartbeat_at"] = time.time()
                if task and event.get("scan_text"):
                    task["stage_text"] = self.clean(event["scan_text"])
        if event_kind == "pipeline_stage":
            self.agent["last_pipeline"] = event
        if event_kind == "reply_preview":
            self.add_inbox(event)
            if event.get("goal_consumed"):
                self.agent["goal"]["text"] = ""
            timings = event.get("timings_ms") or {}
            if isinstance(timings, dict):
                self.latencies.append(timings.get("total_ms", sum(v for v in timings.values() if isinstance(v, (float, int)))))
                self.agent["avg_latency_ms"] = sum(self.latencies) / len(self.latencies)
        mapped = {"result": "extract_result", "draft_sent": "inbox_updated"}.get(event_kind, event_kind)
        allowed = {"log", "stage", "stage_done", "agent_state", "heartbeat", "pipeline_stage", "reply_preview", "inbox_updated", "task_updated", "extract_result", "error"}
        if mapped not in allowed:
            mapped, event = "task_updated", {"task": task, "result": event}
        self.publish(mapped, slot, **event)

    def add_inbox(self, item):
        with self.lock:
            item = self.clean({"id": uuid.uuid4().hex, "time": now(), "handled": False, **item})
            item["status"] = ("needs_context" if item.get("needs_context") else "pending") if item.get("status") in (None, "generated") else item["status"]
            item["handled"] = item["status"] == "sent" or bool(item.get("handled"))
            items = data.get_inbox(self.root)
            items.append(item)
            data.save_inbox(self.root, items)
            self.publish("inbox_updated", item=item)
            return item

    def update_item(self, item_id, changes):
        with self.lock:
            items = data.get_inbox(self.root)
            item = next((i for i in items if i["id"] == item_id), None)
            if item is None:
                raise HTTPException(404, "收件箱条目不存在")
            item.update(changes)
            data.save_inbox(self.root, items)
            self.publish("inbox_updated", item=item)
            return item

    def item(self, item_id):
        with self.lock:
            item = next((i for i in data.get_inbox(self.root) if i["id"] == item_id), None)
        if item is None:
            raise HTTPException(404, "收件箱条目不存在")
        return item

    def command(self, command):
        try:
            self.hub.send_command(command)
        except (RuntimeError, OSError) as exc:
            raise HTTPException(409, "监听进程未运行或已退出") from exc

    def send_draft(self, item, text):
        with self.lock:
            if item["id"] in self.sending:
                raise HTTPException(409, "草稿正在发送，请勿重复提交")
            self.sending.add(item["id"])
            try:
                if self.hub["agent"].busy:
                    request_id = uuid.uuid4().hex
                    pending = {"event": threading.Event(), "result": None, "item_id": item["id"], "text": text}
                    self.command_waiters[request_id] = pending
                    self.command("send_draft:" + json.dumps({"request_id": request_id, "friend_id": item["friend_id"], "friend_name": item["friend_name"], "text": text}, ensure_ascii=False))
                    task = None
                else:
                    task = self.start_task("draft", "send_draft", friend_id=item["friend_id"], friend_name=item["friend_name"], text=text)
                    self.waiters[task["id"]].update(inbox_item_id=item["id"], draft_text=text)
            except Exception:
                self.sending.discard(item["id"])
                raise
        if task:
            try:
                return self.wait_task(task)
            finally:
                # A timed-out worker remains busy, so a second send cannot start.
                self.sending.discard(item["id"])
        if not pending["event"].wait(90):
            pending["timed_out"] = True
            raise HTTPException(504, "发送尚未确认，请查看实时事件，勿重复发送")
        with self.lock:
            self.command_waiters.pop(request_id, None)
            self.sending.discard(item["id"])
        return pending["result"]

    def close(self):
        self.closed.set()
        if self.thread:
            self.thread.join(timeout=2)
        self.hub.close()


def create_app(root_dir=ROOT) -> FastAPI:
    backend = Backend(root_dir)
    root = backend.root

    class SafeJSONResponse(JSONResponse):
        def render(self, content):
            return super().render(backend.clean(content))

    @asynccontextmanager
    async def lifespan(app):
        backend.start_pump()
        yield
        await asyncio.to_thread(backend.close)

    app = FastAPI(title="微信助手本地控制台", lifespan=lifespan, default_response_class=SafeJSONResponse)
    app.state.backend = backend
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    @app.middleware("http")
    async def local_origin(request, call_next):
        origin = request.headers.get("origin")
        if origin and (urlsplit(origin).netloc != request.headers.get("host") or urlsplit(origin).scheme != "http"):
            return SafeJSONResponse({"detail": "仅允许本地同源访问"}, status_code=403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return SafeJSONResponse({"detail": "禁止跨站请求"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ValueError)
    async def value_error(request, exc):
        return SafeJSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return SafeJSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # FastAPI's default includes submitted input, which may contain API keys.
        return SafeJSONResponse({"detail": "请求参数格式无效"}, status_code=422)

    @app.exception_handler(Exception)
    async def internal_error(request, exc):
        return SafeJSONResponse({"detail": f"{type(exc).__name__}: 操作失败，请检查本机配置"}, status_code=500)

    def contact(friend_id):
        data.validate_friend_id(friend_id)
        return next((c for c in data.contacts(root) if c["id"] == friend_id), {"id": friend_id, "name": friend_id})

    def profile_path(friend_id):
        data.validate_friend_id(friend_id)
        return root / "storage/profiles" / (friend_id + ".json")

    def knowledge():
        from knowledge.base import PersonalKnowledgeBase
        return PersonalKnowledgeBase(storage_dir=str(root / "storage"))

    def preferences():
        return data.read_json(root / "storage/desktop_settings.json", {"account_dir": "", "interval": 2})

    def reload_policy():
        if backend.hub["agent"].busy:
            backend.command("reload_policy")

    @app.get("/api/health")
    def health():
        try:
            from wechat.window import WeChatWindow
            window = WeChatWindow()
            wechat = window.get_health(chat_region_path=str(root / "config/chat_region.json")) if hasattr(window, "get_health") else {"connected": bool(window.find())}
        except Exception:
            wechat = {"connected": False, "error": "微信状态暂不可用"}
        sources = root / "storage/knowledge/sources"
        return {"wechat": wechat, "models": data.get_model_settings_summary(root),
                "calibration": {"exists": (root / "config/chat_region.json").is_file(), "path": str(root / "config/chat_region.json")},
                "storage": {"history_count": len(list((root / "storage/history").glob("*.jsonl"))),
                            "profiles_count": len(list((root / "storage/profiles").glob("*.json"))),
                            "knowledge_files": sum(p.is_file() for p in sources.rglob("*"))}}

    @app.get("/api/bootstrap")
    def bootstrap():
        return {"agent": backend.agent.copy(), "health": health(), "contacts_count": len(data.contacts(root)),
                "pending_inbox": sum(not i.get("handled") and i.get("status") != "sent" for i in data.get_inbox(root)),
                "tasks": backend.tasks[-200:], "preferences": preferences(), "policy": policy_store(root).load()}

    @app.post("/api/health/test-llm")
    def test_llm(body: dict = Body(...)):
        task = body.get("task", "chat")
        if task not in ("chat", "memory", "profile"):
            raise ValueError("无效模型任务")
        settings = data.get_model_settings_summary(root)[task]
        started = time.perf_counter()
        try:
            result = backend.wait_task(backend.start_task("job", "test_llm", task=task), timeout=20)
        except HTTPException as exc:
            if exc.status_code == 409:
                raise
            result = {"ok": False, "error": exc.detail}
        return {"ok": bool(result.get("ok")), "task": task, "provider": settings["provider"], "model": settings["model"],
                "latency_ms": result.get("latency_ms", (time.perf_counter() - started) * 1000), "error": result.get("error", "")}

    @app.get("/api/events")
    async def events(request: Request):
        subscriber = queue.Queue(maxsize=256)
        with backend.lock:
            backend.subscribers.add(subscriber)
        async def stream():
            try:
                yield ": connected\n\n"
                tick = time.monotonic()
                while not backend.closed.is_set() and not await request.is_disconnected():
                    try:
                        event = subscriber.get_nowait()
                        yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                    except queue.Empty:
                        if time.monotonic() - tick >= 10:
                            yield ": keepalive\n\n"
                            tick = time.monotonic()
                        await asyncio.sleep(.1)
            finally:
                with backend.lock:
                    backend.subscribers.discard(subscriber)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"})

    @app.get("/api/agent/state")
    def agent_state():
        return backend.agent.copy()

    @app.post("/api/agent/start")
    def agent_start(body: dict = Body(default={})):
        interval = float(body.get("interval", 2))
        if not .2 <= interval <= 3600:
            raise ValueError("轮询间隔须在 0.2 到 3600 秒之间")
        options = {"send": bool(body.get("send", False)), "interval": interval,
                   "goal": str(body.get("goal", "")), "goal_friend_id": str(body.get("goal_friend_id", "")), "goal_once": bool(body.get("goal_once", True))}
        with backend.lock:
            backend.start_task("agent", "agent", **options)
            backend.latencies.clear()
            backend.agent.update(running=True, state="STARTING", auto_send=options["send"], interval=interval, started_at=now(),
                                 scan_status="starting", scan_text="正在启动监听", last_scan_at=None, heartbeat_at=None,
                                 source="", visible_count=0, unread_count=0,
                                 scan_cycles=0, received=0, replied=0, active_contact="", avg_latency_ms=0, last_pipeline=None,
                                 goal={"friend_id": options["goal_friend_id"], "text": options["goal"], "once": options["goal_once"]})
        return {"ok": True, "agent": backend.agent.copy()}

    @app.post("/api/agent/pause")
    def agent_pause():
        backend.command("pause")
        return {"ok": True}

    @app.post("/api/agent/resume")
    def agent_resume():
        backend.command("resume")
        return {"ok": True}

    def stop_slot(slot, force=False):
        if slot not in backend.hub.SLOTS:
            raise ValueError("无效任务槽位")
        with backend.lock:
            backend.hub.stop(slot, force)
            if backend.active[slot]:
                backend.active[slot]["status"] = "stopping"
            if slot == "agent":
                backend.agent["auto_send"] = False
        return {"ok": True}

    @app.post("/api/agent/stop")
    def agent_stop():
        return stop_slot("agent")

    @app.post("/api/agent/force-stop")
    def agent_force_stop():
        return stop_slot("agent", True)

    @app.post("/api/agent/goal")
    def goal(body: dict = Body(...)):
        value = {"friend_id": str(body.get("friend_id", "")), "goal": str(body.get("goal", "")), "once": bool(body.get("once", True))}
        backend.command("set_goal:" + json.dumps(value, ensure_ascii=False))
        backend.agent["goal"] = {"friend_id": value["friend_id"], "text": value["goal"], "once": value["once"]}
        return {"ok": True}

    @app.post("/api/calibrate")
    def calibrate():
        backend.start_task("job", "calibrate")
        return {"ok": True}

    @app.get("/api/inbox")
    def inbox(status: str = "all", friend_id: str = ""):
        states = ("all", "pending", "needs_context", "blocked", "sent", "handled")
        if status not in states:
            raise ValueError("无效收件箱状态")
        items = data.get_inbox(root)
        if friend_id:
            items = [i for i in items if i.get("friend_id") == friend_id]
        def matches(item, state):
            return state == "all" or state == "handled" and bool(item.get("handled")) or state != "handled" and item.get("status", "pending") == state
        counts = {state: sum(matches(i, state) for i in items) for state in states}
        return {"items": [i for i in items if matches(i, status)], "counts": counts}

    @app.post("/api/inbox/clear-handled")
    def clear_handled():
        with backend.lock:
            items = data.get_inbox(root)
            remaining = [i for i in items if not i.get("handled") and i.get("status") != "sent"]
            data.save_inbox(root, remaining)
            backend.publish("inbox_updated", removed=len(items) - len(remaining))
        return {"ok": True, "removed": len(items) - len(remaining)}

    @app.patch("/api/inbox/{item_id}")
    def patch_item(item_id: str, body: dict = Body(...)):
        if set(body) - {"reply", "handled", "status"} or body.get("status", "pending") not in ("pending", "needs_context", "blocked", "sent", "handled"):
            raise ValueError("无效收件箱字段")
        return {"ok": True, "item": backend.update_item(item_id, body)}

    @app.post("/api/inbox/{item_id}/send")
    def send_item(item_id: str, body: dict = Body(default={})):
        item = backend.item(item_id)
        if item.get("status") == "sent":
            return {"ok": True, "item": item, "error": ""}
        text = str(body.get("text", item.get("reply", ""))).strip()
        if not text:
            raise ValueError("草稿不能为空")
        result = backend.send_draft(item, text)
        if result.get("ok"):
            item = backend.update_item(item_id, {"reply": text, "status": "sent", "handled": True})
        return {"ok": bool(result.get("ok")), "item": item, "error": result.get("error", "")}

    @app.post("/api/inbox/{item_id}/regenerate")
    def regenerate(item_id: str, body: dict = Body(default={})):
        item = backend.item(item_id)
        note = str(body.get("note", ""))
        request = dict(friend_id=item["friend_id"], friend_name=item["friend_name"], incoming=item.get("incoming", ""),
                       history=item.get("recent_history", []), goal="\n".join(v for v in (item.get("goal", ""), note) if v))
        result = backend.wait_task(backend.start_task("draft", "retry_draft", **request))
        draft = result.get("drafts", {}).get("草稿", {})
        item = backend.update_item(item_id, {**draft, "status": "needs_context" if draft.get("status") == "needs_context" or draft.get("needs_context") else "pending", "handled": False})
        return {"ok": True, "item": item}

    @app.delete("/api/inbox/{item_id}")
    def delete_item(item_id: str):
        with backend.lock:
            backend.item(item_id)
            data.save_inbox(root, [i for i in data.get_inbox(root) if i["id"] != item_id])
            backend.publish("inbox_updated", deleted=item_id)
        return {"ok": True}

    @app.get("/api/contacts")
    def contacts():
        items, policies = data.get_inbox(root), policy_store(root)
        result = []
        source = data.contacts(root)
        by_account = {}
        for row in source:
            if row.get("wxid"):
                by_account.setdefault(row["wxid"], []).append(row)
        for c in source:
            raw = data.read_json(profile_path(c["id"]), {}) or {}
            meta = data.get_friend_meta(root, c["id"], c["name"])
            count = c["count"] if isinstance(c["count"], int) else 0
            seen = raw.get("history_records_seen")
            if not isinstance(seen, int):
                seen = int(raw.get("message_count") or 0)
            duplicates = [{"id": other["id"], "name": other["name"], "count": other["count"], "latest": other["latest"]}
                          for other in by_account.get(c.get("wxid"), []) if other["id"] != c["id"]]
            result.append({**c, "duplicates": duplicates, "has_profile": bool(raw), "profile_updated": raw.get("updated_time", ""),
                           "profile_version": raw.get("model_version", 1), "history_delta": max(0, count - seen),
                           "policy_mode": policies.get_contact_policy(c["id"], c["name"]).get("mode", "inherit"),
                           "pending_count": sum(i.get("friend_id") == c["id"] and not i.get("handled") and i.get("status") != "sent" for i in items),
                           "relation": meta.get("relation", ""), "tags": meta.get("tags", [])})
        return {"contacts": result}

    def change_history(operation, identifier):
        with backend.lock:
            if any(backend.hub[s].busy for s in ("agent", "draft")) or (
                    backend.hub["job"].busy and (backend.active["job"] or {}).get("operation") != "test_llm"):
                raise HTTPException(409, "请先停止监听并等待正在使用聊天记录的任务完成")
            try:
                result = operation(root, identifier)
            except FileNotFoundError as exc:
                raise HTTPException(404, "记录已移动或不存在，请刷新列表") from exc
            except FileExistsError as exc:
                raise HTTPException(409, "已有此联系人的本地历史，恢复不会覆盖现有文件") from exc
            except OSError as exc:
                raise HTTPException(409, "无法移动记录，请关闭正在使用该文件的程序并重试") from exc
            backend.publish("task_updated", "job", history_changed=True)
            return {"ok": True, **result}

    @app.get("/api/history-trash")
    def history_trash():
        with backend.lock:
            return {"items": list_deleted_history(root)}

    @app.delete("/api/contacts/{friend_id}/history")
    def recycle_local_history(friend_id: str, body: dict = Body(...)):
        data.validate_friend_id(friend_id)
        if body.get("confirm_id") != friend_id:
            raise ValueError("请确认要移入回收站的联系人")
        with backend.lock:
            if "version" in body and contact(friend_id).get("history_version") != body["version"]:
                raise HTTPException(409, "聊天记录已更新，请刷新后重新确认")
            return change_history(delete_history, friend_id)

    @app.post("/api/history-trash/{trash_id}/restore")
    def restore_local_history(trash_id: str):
        return change_history(restore_history, trash_id)

    @app.get("/api/contacts/{friend_id}/history")
    def history(friend_id: str, keyword: str = "", sender: str = "全部", start: str = "", end: str = "", page: int = Query(0, ge=0), size: int = Query(100, ge=1, le=1000)):
        contact(friend_id)
        path = root / "storage/history" / (friend_id + ".jsonl")
        rows, total, invalid = data.history_page(path, keyword=keyword, sender=sender, start=start, end=end, page=page, size=size) if path.exists() else ([], 0, 0)
        return {"rows": [dict(zip(("time", "sender", "text"), row)) for row in rows], "total": total, "page": page, "total_pages": (total + size - 1) // size, "invalid": invalid}

    @app.get("/api/contacts/{friend_id}/profile")
    def profile(friend_id: str):
        from memory.profile_reviews import claims_in, load_reviews
        from memory.person_model import render_model
        path = profile_path(friend_id)
        raw = data.read_json(path, {}) or {}
        return {"exists": path.is_file(), "version": raw.get("model_version", 1), "rendered": render_model(raw) if raw else "",
                "raw": raw, "updated_time": raw.get("updated_time", ""), "claims": list(claims_in(raw)),
                "reviews": load_reviews(path), "evidence": {e["id"]: e for e in raw.get("evidence", []) if isinstance(e, dict) and "id" in e}}

    @app.post("/api/contacts/{friend_id}/profile/generate")
    def generate_profile(friend_id: str):
        c = contact(friend_id)
        backend.start_task("job", "friend_profile", friend_id=friend_id, name=c["name"])
        return {"ok": True}

    @app.post("/api/contacts/{friend_id}/evidence/review")
    def review(friend_id: str, body: dict = Body(...)):
        from memory.profile_reviews import save_review
        if body.get("status") not in ("认可", "不准确", "已过时") or not body.get("statement"):
            raise ValueError("无效证据反馈")
        with backend.lock:
            save_review(profile_path(friend_id), body["statement"], body["status"], body.get("note", ""))
        return {"ok": True}

    @app.get("/api/contacts/{friend_id}/evidence/context")
    def evidence_context(friend_id: str, source_id: str = "", time: str = "", quote: str = "", sender: str = ""):
        from desktop.drafts import history_rows
        contact(friend_id)
        path = root / "storage/history" / (friend_id + ".jsonl")
        rows = history_rows(path) if path.exists() else []
        matches = [i for i, row in enumerate(rows) if (row.get("source_id") == source_id if source_id else bool(time or quote) and (not time or row["time"] == time) and (not quote or quote in row["text"]) and (not sender or row["sender"] == sender))]
        if len(matches) != 1:
            return {"found": False, "context": []}
        index = matches[0]
        return {"found": True, "context": [{**rows[i], "highlight": i == index} for i in range(max(0, index - 3), min(len(rows), index + 4))]}

    @app.post("/api/contacts/{friend_id}/try-draft")
    def try_draft(friend_id: str, body: dict = Body(...)):
        c = contact(friend_id)
        incoming = str(body.get("incoming", "")).strip()
        if not incoming:
            raise ValueError("请输入对方消息")
        result = backend.wait_task(backend.start_task("draft", "try_draft", friend_id=friend_id, friend_name=c["name"], incoming=incoming, goal=body.get("goal", "")))
        draft = result.get("drafts", {}).get("草稿", {})
        item = backend.add_inbox({**draft, "friend_id": friend_id, "friend_name": c["name"], "incoming": incoming, "goal": body.get("goal", "")})
        return {"ok": True, "draft": draft, "inbox_item": item}

    @app.post("/api/contacts/{friend_id}/replay")
    def replay(friend_id: str, body: dict = Body(...)):
        c = contact(friend_id)
        result = backend.wait_task(backend.start_task("draft", "replay_draft", friend_id=friend_id, friend_name=c["name"], chosen=[body.get("time", ""), body.get("text", "")]))
        drafts = result.get("drafts", {})
        actual = drafts.pop("actual", "")
        return {"ok": True, "drafts": drafts, "actual": actual}

    @app.get("/api/contacts/{friend_id}/policy")
    def contact_policy(friend_id: str):
        c = contact(friend_id)
        return policy_store(root).get_contact_policy(friend_id, c["name"])

    @app.put("/api/contacts/{friend_id}/policy")
    def set_contact_policy(friend_id: str, body: dict = Body(...)):
        contact(friend_id)
        if body.get("mode") not in ("inherit", "auto", "draft", "ignore"):
            raise ValueError("无效联系人策略")
        with backend.lock:
            value = policy_store(root).set_contact_policy(friend_id, body["mode"], cooldown_seconds=body.get("cooldown_seconds"), notes=body.get("notes"))
        reload_policy()
        return value

    @app.get("/api/contacts/{friend_id}/meta")
    def meta(friend_id: str):
        c = contact(friend_id)
        return data.get_friend_meta(root, friend_id, c["name"])

    @app.put("/api/contacts/{friend_id}/meta")
    def set_meta(friend_id: str, body: dict = Body(...)):
        c = contact(friend_id)
        with backend.lock:
            return data.save_friend_meta(root, c["name"], friend_id, body)

    def vector(friend_id):
        from memory.vector_memory import VectorMemory
        contact(friend_id)
        return VectorMemory(friend_id, persist_dir=str(root / "storage/vector_db/chroma"))

    @app.get("/api/contacts/{friend_id}/memories")
    def memories(friend_id: str, q: str = "", limit: int = Query(50, ge=1, le=500)):
        vm = vector(friend_id)
        rows = vm.search(q, limit=limit) if q else vm.list_all(limit=limit)
        return {"memories": rows, "count": len(rows)}

    @app.delete("/api/contacts/{friend_id}/memories/{mem_id}")
    def delete_memory(friend_id: str, mem_id: str):
        vector(friend_id).delete(mem_id)
        return {"ok": True}

    @app.post("/api/extract")
    def extract(body: dict = Body(...)):
        mode = body.get("mode")
        if mode not in ("name", "wxid", "current"):
            raise ValueError("无效提取模式")
        value = str(body.get("value", "")).strip()
        if mode != "current" and not value:
            raise ValueError("请填写联系人")
        task = backend.start_task("job", "extract", **({mode: value} if mode != "current" else {}), account_dir=preferences().get("account_dir", ""))
        return {"ok": True, "task_id": task["id"]}

    @app.post("/api/extract/batch")
    def batch_extract():
        task = backend.start_task("job", "batch_extract", account_dir=preferences().get("account_dir", ""))
        return {"ok": True, "task_id": task["id"]}

    def style_storage():
        from personal.style_storage import StyleStorage
        return StyleStorage(str(root / "storage/personal/my_style.json"))

    @app.get("/api/personal")
    def personal():
        from agent.prompt import PromptBuilder
        identity = data.read_json(root / "storage/profile.json", {}) or {}
        style = style_storage().load()
        prompt = PromptBuilder().build(message={"content": "你好"}, profile=identity, personal_style=style)
        text = style.get_profile_text(include_samples=True) if hasattr(style, "get_profile_text") else str(getattr(style, "summary", ""))
        return {"identity": identity, "style": style.to_dict(), "style_text": text, "prompt_preview": prompt,
                "has_previous": (root / "storage/personal/my_style.json.previous.json").is_file()}

    @app.put("/api/personal/identity")
    def identity(body: dict = Body(...)):
        if not all(k in body for k in ("name", "current_status", "hobbies")):
            raise ValueError("请填写完整个人信息")
        with backend.lock:
            data.save_identity(body, root)
        return {"ok": True}

    @app.post("/api/personal/style/generate")
    def style_generate(body: dict = Body(default={})):
        backend.start_task("job", "personal_profile", use_llm=bool(body.get("use_llm", True)))
        return {"ok": True}

    @app.post("/api/personal/style/restore")
    def style_restore():
        with backend.lock:
            if (backend.active["job"] or {}).get("operation") == "personal_profile":
                raise HTTPException(409, "个人画像正在生成，请完成或停止后再恢复")
            style_storage().restore_previous()
        return {"ok": True}

    @app.get("/api/knowledge")
    def get_knowledge():
        kb = knowledge()
        if hasattr(kb, "list_documents"):
            documents = kb.list_documents()
        else:
            documents = [{"filename": p.relative_to(kb.source_dir).as_posix(), "size": p.stat().st_size} for p in kb.source_dir.rglob("*") if p.is_file()]
        documents = [dict(document) for document in documents]
        content_limit = 512 * 1024
        for document in documents:
            try:
                path = document_path(kb, document.get("filename", ""))
                if path.stat().st_size > content_limit:
                    continue
                # Bound the read too, in case a file grows after stat().
                with path.open("rb") as source:
                    content = source.read(content_limit + 1)
                if len(content) > content_limit:
                    continue
                try:
                    text = content.decode("utf-8")
                except UnicodeDecodeError:
                    text = content.decode("gb18030")
                # Match text-mode universal newlines for the browser editor.
                document["content"] = text.replace("\r\n", "\n").replace("\r", "\n")
            except (OSError, ValueError):
                # Missing, unreadable or non-text files still retain their metadata.
                continue
        return {"documents": documents, "policy": kb.load_policy(), "source_dir": str(kb.source_dir)}

    def document_path(kb, filename):
        if not filename or "\\" in filename or Path(filename).is_absolute():
            raise ValueError("知识文件路径无效")
        path = (kb.source_dir / filename).resolve()
        if kb.source_dir.resolve() not in path.parents:
            raise ValueError("知识文件路径越界")
        return path

    @app.post("/api/knowledge/document")
    def save_document(body: dict = Body(...)):
        kb = knowledge()
        filename = str(body.get("filename", ""))
        path = document_path(kb, filename)
        with backend.lock:
            if hasattr(kb, "save_document"):
                kb.save_document(filename, str(body.get("content", "")))
            else:
                data.write_text_atomic(str(path), str(body.get("content", "")))
        return {"ok": True}

    @app.delete("/api/knowledge/document")
    def delete_document(body: dict = Body(...)):
        kb = knowledge()
        filename = str(body.get("filename", ""))
        path = document_path(kb, filename)
        with backend.lock:
            if hasattr(kb, "delete_document"):
                kb.delete_document(filename)
            else:
                path.unlink(missing_ok=True)
        return {"ok": True}

    @app.put("/api/knowledge/policy")
    def knowledge_policy(body: dict = Body(...)):
        policy = body.get("policy")
        if not isinstance(policy, dict):
            raise ValueError("策略必须是对象")
        kb = knowledge()
        with backend.lock:
            if hasattr(kb, "save_policy"):
                kb.save_policy(policy)
            else:
                data.write_json_atomic(str(kb.policy_path), policy)
        return {"ok": True, "policy": kb.load_policy()}

    @app.post("/api/knowledge/import")
    def import_knowledge():
        backend.start_task("job", "knowledge_import")
        return {"ok": True}

    @app.post("/api/knowledge/search")
    def search_knowledge(body: dict = Body(...)):
        friend = str(body.get("friend_id", ""))
        contact(friend)
        limit = int(body.get("limit", 5))
        if not 1 <= limit <= 100:
            raise ValueError("检索数量无效")
        return {"results": knowledge().search(str(body.get("query", "")), friend_id=friend, friend_name=str(body.get("friend_name", "")), limit=limit)}

    @app.get("/api/settings")
    def settings():
        return {"local": preferences(), "models": data.get_model_settings_summary(root), "policy": policy_store(root).load(), "providers": list(data.PROVIDERS)}

    @app.put("/api/settings/local")
    def local_settings(body: dict = Body(...)):
        data.save_preferences(body, root)
        return {"ok": True}

    @app.put("/api/settings/models")
    def model_settings(body: dict = Body(...)):
        values = body.get("values")
        if not isinstance(values, dict):
            raise ValueError("模型设置必须是对象")
        with backend.lock:
            data.save_models(root / ".env", values)
        return {"ok": True, "models": data.get_model_settings_summary(root)}

    @app.put("/api/settings/policy")
    def settings_policy(body: dict = Body(...)):
        if not isinstance(body.get("policy"), dict):
            raise ValueError("策略必须是对象")
        with backend.lock:
            saved = policy_store(root).save(body["policy"])
        reload_policy()
        return {"ok": True, "policy": saved}

    @app.get("/api/tasks")
    def tasks():
        with backend.lock:
            return {"tasks": backend.tasks[-200:], "active": backend.active.copy(), "logs": list(backend.logs),
                    "contact_choices": backend.contact_choices.copy()}

    @app.post("/api/tasks/stop")
    def task_stop(body: dict = Body(...)):
        with backend.lock:
            if body.get("task_id") and (backend.active.get(body.get("slot")) or {}).get("id") != body["task_id"]:
                raise HTTPException(409, "原任务已经结束，请刷新任务列表")
            return stop_slot(body.get("slot"), bool(body.get("force", False)))

    web = root / "desktop/web"

    @app.get("/", include_in_schema=False)
    def index():
        if not (web / "index.html").is_file():
            raise HTTPException(503, "现代界面资源尚未就绪")
        return FileResponse(web / "index.html")

    # Only SPA assets; never mount project root or storage.
    app.mount("/", StaticFiles(directory=str(web), check_dir=False), name="web")
    return app


def open_app_window(url):
    candidates = [shutil.which("msedge"), shutil.which("chrome")]
    for base in (os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES"), os.environ.get("LOCALAPPDATA")):
        if base:
            candidates += [str(Path(base) / "Microsoft/Edge/Application/msedge.exe"), str(Path(base) / "Google/Chrome/Application/chrome.exe")]
    candidates.sort(key=lambda p: 0 if p and "msedge" in p.lower() else 1)
    for executable in candidates:
        if executable and Path(executable).is_file():
            subprocess.Popen([executable, "--app=" + url, "--window-size=1360,860"],
                             creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            return
    webbrowser.open(url)


def run_web_app(root_dir=ROOT, port=0, open_browser=True):
    import uvicorn
    root = Path(root_dir).resolve()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", int(port)))
    sock.listen(128)
    actual_port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{actual_port}"
    port_file = root / "storage/web_ui_port.json"
    data.write_json_atomic(str(port_file), {"port": actual_port, "url": url, "pid": os.getpid()})
    server = uvicorn.Server(uvicorn.Config(create_app(root), host="127.0.0.1", port=actual_port, log_level="warning"))
    if open_browser:
        def launch():
            while not server.started and not server.should_exit:
                time.sleep(.05)
            if server.started:
                open_app_window(url)
        threading.Thread(target=launch, name="desktop-launch", daemon=True).start()
    try:
        server.run(sockets=[sock])
    finally:
        server.should_exit = True
        sock.close()
        record = data.read_json(port_file, {})
        if record.get("pid") == os.getpid():
            port_file.unlink(missing_ok=True)
