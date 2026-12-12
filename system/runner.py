"""
系统运行器
管理整个 AI Agent 程序的生命周期和主循环

数据流:
  MessageListener(轮询消息) → ChatAgent(处理+回复) → 循环

状态:
  RUNNING  — 正常运行
  PAUSED   — 暂停（手动或微信断连）
  STOPPED  — 已停止
"""

import sys
import os
import time
import signal
import threading
import queue
from concurrent.futures import ThreadPoolExecutor
from enum import Enum

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from wechat.window import WeChatWindow
from wechat.native_chat import unread_sessions, select_session, read_title
from listener.message_listener import MessageListener
from wechat.unread_detector import UnreadDetector
from wechat.contact_switcher import ContactSwitcher
from wechat.identity_verifier import ChatIdentityVerifier
from context.friend_context import FriendContextManager
from context.identity_resolver import IdentityResolver
from memory.friend_registry import FriendRegistry
from context.title_name_validator import TitleNameValidator
from memory.memory_manager import MemoryManager
from memory.memory_service import MemoryService
from knowledge.base import PersonalKnowledgeBase
from agent.agent import ChatAgent
from parser.message import Message
from listener.chat_tracker import ChatTracker
from utils.privacy import display_text


class State(Enum):
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    STOPPED = "STOPPED"


class AgentRunner:
    """AI Agent 运行器

    统一管理: 微信窗口、消息监听、Agent、记忆系统，
    在单一主循环中协调所有模块。

    用法:
        runner = AgentRunner()
        runner.start()   # 阻塞运行，Ctrl+C 停止
    """

    def __init__(self, auto_send: bool = True, listen_interval: float = 2.0):
        """
        Args:
            auto_send:       是否自动发送到微信
            listen_interval: 消息轮询间隔（秒）
        """
        self.auto_send = auto_send
        self.listen_interval = listen_interval
        self._state = State.STOPPED
        self.on_event = None
        self._commands = queue.Queue()
        self._background = None
        self._last_refresh = 0.0
        self._policy = None
        self._last_sent = {}
        self._stop_requested = False

        # 各模块
        self._wechat: WeChatWindow | None = None
        self._listener: MessageListener | None = None
        self._unread_detector: UnreadDetector | None = None
        self._switcher: ContactSwitcher | None = None
        self._memory: MemoryManager | None = None
        self._knowledge: PersonalKnowledgeBase | None = None
        self._agent: ChatAgent | None = None

        # 统计
        self._start_time: str = ""
        self._msg_received: int = 0
        self._msg_replied: int = 0
        self._scan_cycles: int = 0       # 轮询计数
        self._last_scan_at = None
        self._visible_count = 0
        self._unread_count = 0
        self._scan_status = "starting"
        self._scan_text = "正在准备监听"
        self._processed_contacts = set()  # 本轮已处理的联系人
        self._unread_cooldown: dict[str, float] = {}  # 未读处理冷却（秒级时间戳）
        self._unread_false_positive: dict[str, float] = {}  # 红点误报冷却
        self._UNREAD_COOLDOWN_SEC = 8.0
        self._UNREAD_FALSE_COOLDOWN_SEC = 120.0  # 误报后 2 分钟内不再切换
        self._IDENTITY_RETRY = 3
        self._IDENTITY_RETRY_DELAY = 0.45

    # ========== 生命周期 ==========

    def start(self):
        """启动系统"""
        self._state = State.RUNNING
        self._start_time = time.strftime("%Y-%m-%d %H:%M:%S")

        print("\n" + "=" * 60)
        print("  🤖 WeChat AI Agent 启动")
        print(f"  时间: {self._start_time}")
        print(f"  自动发送: {'是' if self.auto_send else '否'}")
        print(f"  轮询间隔: {self.listen_interval}s")
        print("=" * 60)

        # 1. 初始化微信
        self._wechat = WeChatWindow()
        if not self._wechat.find():
            raise RuntimeError(self._wechat.find_error)
        self._emit("stage", stage="init", text="已连接微信，正在加载监听和记忆模块")
        rect = self._wechat.get_rectangle()
        if rect["left"] < 0 or rect["top"] < 0:
            print("⚠️ 微信窗口部分超出屏幕，红点检测可能失败！")
            print("   请把微信窗口完全移到屏幕内")

        # 2. 初始化记忆
        self._memory = MemoryManager()

        # 3. 初始化监听 + 未读检测 + 切换器 + 身份验证
        self._listener = MessageListener(interval=self.listen_interval)
        self._unread_detector = UnreadDetector()
        self._unread_detector.set_window_rect(self._wechat.get_rectangle())
        self._switcher = ContactSwitcher()
        self._switcher.set_window_rect(self._wechat.get_rectangle())
        self._verifier = ChatIdentityVerifier()
        self._verifier.set_window_rect(self._wechat.get_rectangle())
        self._friend_ctx = FriendContextManager()
        self._identity = IdentityResolver()
        self._identity.set_window_rect(self._wechat.get_rectangle())
        self._memory_service = MemoryService()
        self._friend_registry = self._memory_service.store.registry
        self._friend_registry.friends = self._memory_service.store.friends
        self._memory.friends = self._memory_service.store.friends
        if hasattr(self._identity, "_name_mapper"):
            self._identity._name_mapper = self._friend_registry.name_mapper
        self.reload_policy()
        self._knowledge = PersonalKnowledgeBase()
        self._knowledge.ensure_layout()
        self._title_validator = TitleNameValidator()

        self._start_background_sync()

        # 4. 初始化 Agent（从记忆加载画像和风格）
        self._agent = ChatAgent(
            profile=self._memory.get_user_profile(),
            style=self._memory.get_style(),
            auto_send=self.auto_send,
        )
        self._agent.conversation_goal = ""
        # 传入窗口坐标用于定位输入框
        self._agent.set_window_rect(self._wechat.get_rectangle())
        self._agent.set_wechat(self._wechat)
        self._agent.set_pre_send_guard(self._auto_send_guard)

        # 5. 进入主循环
        previous = None
        if threading.current_thread() is threading.main_thread():
            previous = signal.signal(signal.SIGTERM, lambda *_: self.stop())
        self._emit("agent_ready", auto_send=self.auto_send, interval=self.listen_interval)
        try:
            self._run_loop()
        finally:
            if previous is not None:
                signal.signal(signal.SIGTERM, previous)

    def stop(self):
        """停止系统"""
        self._stop_requested = True
        self._state = State.STOPPED
        self.auto_send = False
        if self._agent:
            self._agent.auto_send = False
        if self._background:
            self._background.shutdown(wait=False, cancel_futures=True)
        if self._listener:
            self._listener.stop()
        if hasattr(self, "_memory_service") and self._memory_service:
            self._memory_service.shutdown(wait=False, timeout=0.0)
        print(f"\n👋 系统已停止 | 收到: {self._msg_received} | 回复: {self._msg_replied}")

    def pause(self):
        """暂停监听"""
        self._state = State.PAUSED
        if self._agent:
            self._agent.auto_send = False
        print("\n⏸️ 系统已暂停")

    def resume(self):
        """恢复监听"""
        self._state = State.RUNNING
        print("\n▶️ 系统已恢复")

    # ========== 主循环 ==========

    def _emit(self, kind, **data):
        callback = getattr(self, "on_event", None)
        if callback:
            try:
                callback({"kind": kind, **data})
            except Exception:
                pass  # Telemetry must never cause a duplicate reply.

    def reload_policy(self):
        try:
            from context.contact_policy import ContactPolicyStore
        except ImportError:
            self._policy = None
            return
        self._policy = ContactPolicyStore()
        self._policy.load()

    def _policy_action(self, friend_id, friend_name):
        policy = getattr(self, "_policy", None)
        action = policy.effective_action(friend_id, friend_name, self.auto_send) if policy else ("auto" if self.auto_send else "draft")
        if action == "auto" and policy and hasattr(policy, "get_contact_policy"):
            cooldown = policy.get_contact_policy(friend_id, friend_name).get("cooldown_seconds", 0)
            if time.monotonic() - self._last_sent.get(friend_id, float("-inf")) < cooldown:
                return "draft"
        return action

    def _start_background_sync(self):
        def sync():
            try:
                from memory.embedding import warmup_embedding_async
                warmup_embedding_async()
            except (ImportError, AttributeError):
                pass
            except Exception:
                self._emit("log", text="向量预热失败，可在后续检索时重试")
            try:
                from personal.style_analyzer import StyleAnalyzer
                StyleAnalyzer().sync_from_storage(force=False, stats_only=True)
            except Exception:
                self._emit("log", text="个人风格后台同步跳过")
            try:
                if self._state != State.STOPPED:
                    self._memory_service.sync_all_friend_profiles(force=False)
            except Exception:
                self._emit("log", text="好友画像后台同步跳过")
        threading.Thread(target=sync, name="agent-warmup", daemon=True).start()

    def _refresh_window(self):
        if not self._wechat:
            return True
        if time.monotonic() - self._last_refresh < 2:
            return True
        ensure = getattr(self._wechat, "ensure_connected", None)
        if ensure and not ensure():
            return False
        rect = self._wechat.get_rectangle()
        for name in ("_unread_detector", "_switcher", "_verifier", "_identity", "_agent"):
            obj = getattr(self, name, None)
            if obj and hasattr(obj, "set_window_rect"):
                obj.set_window_rect(rect)
        self._last_refresh = time.monotonic()
        return True

    def queue_draft(self, **request):
        self._commands.put(request)

    def _drain_commands(self):
        while not self._commands.empty() and self._state != State.STOPPED and not self._stop_requested:
            request = self._commands.get_nowait()
            result = self.send_draft_text(request.get("friend_id", ""), request.get("friend_name", ""), request.get("text", ""))
            self._emit("draft_sent", request_id=request.get("request_id", ""), **result)

    def send_draft_text(self, friend_id: str, friend_name: str, text: str) -> dict:
        result = _send_verified(friend_id, friend_name, text, verifier=self._verify_before_send,
                                wechat=self._wechat, policy=getattr(self, "_policy", None))
        if result.get("ok"):
            self._last_sent[friend_id] = time.monotonic()
        return result

    def _run_loop(self):
        """Recover per iteration; PAUSED remains alive and accepts explicit drafts."""
        try:
            while self._state != State.STOPPED:
                try:
                    self._drain_commands()
                    started = time.monotonic()
                    self._heartbeat()
                    if self._state == State.PAUSED:
                        time.sleep(min(self.listen_interval, 0.5))
                        continue
                    if not self._refresh_window():
                        self._heartbeat("warning", "微信窗口已断开，正在重连")
                        time.sleep(min(self.listen_interval, 1))
                        continue
                    handle = getattr(self._wechat, "_window", None)
                    if handle and handle.isMinimized:
                        self._heartbeat("warning", "微信已最小化，请还原到聊天界面，监听会自动恢复")
                        time.sleep(min(self.listen_interval, 1))
                        continue
                    self._scan_cycles += 1
                    raw = unread_sessions(self._wechat)
                    if raw is None:
                        raw = []
                        if self._unread_detector and (not handle or handle.isActive):
                            raw = self._unread_detector.detect_unread() or []
                    self._unread_count = len(raw)
                    self._emit("pipeline_stage", stage="detect", reset=True,
                               ms=(time.monotonic() - started) * 1000)
                    handled = False
                    for contact in self._filter_actionable_unread(raw):
                        if self._state != State.RUNNING:
                            break
                        handled = self._handle_unread(contact) or handled
                    if not handled and self._state == State.RUNNING:
                        self._scan_chat()
                    time.sleep(max(.05, self.listen_interval - (time.monotonic() - started)))
                except Exception as exc:
                    self._heartbeat("warning", f"{type(exc).__name__}，微信暂不可用，正在重试")
                    self._emit("error", text=f"{type(exc).__name__}: 微信暂不可用，稍后重试")
                    time.sleep(min(max(self.listen_interval, .2), 3))
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    def _heartbeat(self, status=None, text=None):
        if status:
            self._scan_status, self._scan_text = status, text
        self._emit("heartbeat", state=self._state.value, scan_cycles=self._scan_cycles,
                   active_contact=getattr(getattr(self, "_friend_ctx", None), "friend_name", ""),
                   received=self._msg_received, replied=self._msg_replied,
                   scan_status=self._scan_status, scan_text=self._scan_text,
                   last_scan_at=self._last_scan_at, visible_count=self._visible_count,
                   unread_count=self._unread_count, source=getattr(self._listener, "source", ""))

    def _filter_actionable_unread(self, unread: list[dict]) -> list[dict]:
        """过滤处于误报/短冷却中的联系人，其他人不受影响"""
        now = time.time()
        result = []
        for contact in unread:
            name = contact.get("name", "")
            if not name:
                continue
            if now - self._unread_false_positive.get(name, 0) < self._UNREAD_FALSE_COOLDOWN_SEC:
                continue
            if now - self._unread_cooldown.get(name, 0) < self._UNREAD_COOLDOWN_SEC:
                continue
            result.append(contact)
        return result

    def _handle_unread(self, contact: dict) -> bool:
        """处理未读联系人。返回 True 表示已处理新消息。"""
        name = contact["name"]

        last_handled = self._unread_cooldown.get(name, 0)
        if time.time() - last_handled < self._UNREAD_COOLDOWN_SEC:
            print(f"\n⏭ 未读冷却: {name}（{self._UNREAD_COOLDOWN_SEC}s 内已处理）")
            return False

        print(f"\n🔔 未读: {name}")
        if not self._title_validator.is_auto_reply_allowed(name):
            self._unread_false_positive[name] = time.time()
            ok, reason = self._title_validator.validate(name)
            print(f"  ⏭ 跳过无效/系统联系人: {name} ({reason if not ok else 'no_auto_reply'})")
            return False

        friend_id = self._friend_registry.get_friend_id(name) or ""
        if self._policy_action(friend_id, name) == "ignore":
            self._unread_false_positive[name] = time.time()
            return False

        for attempt in range(2):
            if "item" in contact:
                try:
                    select_session(contact["item"])
                except Exception:
                    self._heartbeat("warning", "发现未读会话，无法切换，请在微信打开该会话")
                    self._unread_cooldown[name] = time.time()
                    return False
            else:
                if self._wechat and not self._wechat.activate():
                    return False
                if self._switcher.switch_to(name, contact["y"]) is False:
                    return False
            time.sleep(0.6)
            if "item" in contact:
                verified = self._names_match(read_title(self._wechat), name)
            else:
                verified = self._verifier.verify(name)
            if verified:
                break
        else:
            self._unread_false_positive[name] = time.time()
            self._heartbeat("warning", "未读会话标题核验失败，已跳过")
            return False

        if self._agent:
            self._agent.clear_context()
        self._memory_service.clear_session()
        print(f"✅ 身份确认: {name}")
        had_new = self._scan_chat(expected_name=name)
        self._unread_cooldown[name] = time.time()

        if had_new:
            self._unread_false_positive.pop(name, None)
            return True

        # A delayed frame is not proof of a false badge. Keep the short cooldown.
        return False

    @staticmethod
    def _names_match(a: str, b: str) -> bool:
        a = (a or "").strip()
        b = (b or "").strip()
        if not a or not b:
            return False
        return a == b

    def _verify_before_send(self, expected_name: str) -> bool:
        """LLM 返回后、键盘发送前再次精确核对当前聊天标题。"""
        expected_name = (expected_name or "").strip()
        if not expected_name or not self._wechat or not self._listener:
            return False

        try:
            if not self._wechat.activate():
                return False
            rect = self._wechat.get_rectangle()
            self._verifier.set_window_rect(rect)
            current_name = self._listener.refresh_chat_partner(allow_stale=False)
            if current_name and self._names_match(current_name, expected_name):
                return True
            print(
                f"🛑 发送前联系人已变化: "
                f"期望={expected_name}, 当前={current_name or '(无法识别)'}"
            )
            return False
        except Exception as e:
            print(f"🛑 发送前身份复核异常: {e}")
            return False

    def _auto_send_guard(self, expected_name):
        if self._state != State.RUNNING or self._stop_requested:
            return False
        friend_id = getattr(getattr(self, "_friend_ctx", None), "friend_id", "")
        if self._policy_action(friend_id, expected_name) != "auto":
            return False
        return self._verify_before_send(expected_name)

    def _resolve_chat_identity(self, expected_name: str = "") -> tuple[str, str]:
        """
        解析当前聊天窗口身份，返回 (friend_id, friend_name)。

        expected_name: 从未读切换进来时传入，必须与标题栏一致才继续。
        """
        expected_name = (expected_name or "").strip()

        for attempt in range(self._IDENTITY_RETRY):
            self._identity.set_window_rect(self._wechat.get_rectangle())
            self._verifier.set_window_rect(self._wechat.get_rectangle())

            title_name = self._listener.refresh_chat_partner(allow_stale=False)
            if not title_name:
                if not self._wechat.activate():
                    return "", ""
                _, title_name = self._identity.resolve()

            resolved_name = ""

            if expected_name:
                if title_name and self._names_match(title_name, expected_name):
                    resolved_name = title_name
                elif not title_name and self._wechat.activate() and self._verifier.verify(expected_name):
                    resolved_name = expected_name
                else:
                    if attempt < self._IDENTITY_RETRY - 1:
                        time.sleep(self._IDENTITY_RETRY_DELAY)
                        continue
                    print(
                        f"🛑 身份未确认: 期望={expected_name}, "
                        f"标题={title_name or '(空)'}"
                    )
                    return "", ""
            elif title_name:
                resolved_name = title_name
            else:
                if attempt < self._IDENTITY_RETRY - 1:
                    time.sleep(self._IDENTITY_RETRY_DELAY)
                    continue
                print("🛑 无法识别当前聊天对象，跳过（禁止沿用上一联系人）")
                return "", ""

            if not self._title_validator.is_auto_reply_allowed(resolved_name):
                ok, reason = self._title_validator.validate(resolved_name)
                print(f"  ⏭ 跳过无效/系统联系人: {resolved_name} ({reason if not ok else 'no_auto_reply'})")
                return "", ""

            friend_id = self._friend_registry.ensure_friend(resolved_name)
            if friend_id:
                return friend_id, resolved_name

            if attempt < self._IDENTITY_RETRY - 1:
                time.sleep(self._IDENTITY_RETRY_DELAY)

        return "", ""

    def _bind_chat_session(self, friend_id: str, friend_name: str):
        """切换好友时清旧会话并绑定新身份（记忆/Agent 隔离）"""
        if self._friend_ctx.friend_id and self._friend_ctx.friend_id != friend_id:
            print(f"  🔀 切换会话: {self._friend_ctx.friend_name} → {friend_name}")
            if self._agent:
                self._agent.clear_context()
            self._memory_service.clear_session()
            # 等待聊天区刷新，避免仍显示上一人的消息
            time.sleep(0.35)

        self._friend_ctx.set_friend(friend_id, friend_name)
        self._memory_service.bind_friend(friend_id, friend_name)
        self._listener.chat_partner = friend_name

    def _scan_chat(self, expected_name: str = "") -> bool:
        """扫描当前聊天区。返回 True 表示检测到并处理了新的 friend 消息。"""
        try:
            friend_id, friend_name = self._resolve_chat_identity(expected_name)
            if not friend_id:
                self._heartbeat("warning", "当前会话无法确认或被策略排除，请打开需要监听的聊天")
                return False

            self._bind_chat_session(friend_id, friend_name)

            ocr_started = time.perf_counter()
            all_msgs = self._listener.poll_messages(lock_partner=friend_name)
            if getattr(self._listener, "read_error", ""):
                self._heartbeat("warning", self._listener.read_error)
                return False

            if self._listener.chat_partner and not self._names_match(
                self._listener.chat_partner, friend_name
            ):
                print(
                    f"🛑 轮询后身份漂移: {friend_name} → {self._listener.chat_partner}，中止"
                )
                return False

            self._visible_count = len(all_msgs)
            if not all_msgs:
                self._heartbeat("warning", "未读到消息气泡，请确认聊天已打开或重新校准聊天区域")
                return False
            self._last_scan_at = time.time()
            tracker: ChatTracker = self._listener.get_tracker()
            exact = getattr(self._listener, "source", "") == "微信控件"
            new_msgs = tracker.diff(friend_id, all_msgs, allow_initial_latest=bool(expected_name),
                                    exact_text=exact)
            self._emit("pipeline_stage", stage="ocr", friend_name=friend_name,
                       ms=(time.perf_counter() - ocr_started) * 1000)

            friend_new = [m for m in new_msgs if tracker.is_friend_message(m)]
            if not friend_new:
                self._heartbeat("ok", "已读取当前对话，等待新消息")
                return False

            unreplied = tracker.get_unreplied_friend_msgs(friend_id, friend_new)
            if not unreplied:
                return False

            if all_msgs and tracker.is_me_message(all_msgs[-1]):
                # 当前屏幕最后一条已经是“我”的消息，视为人工或既有回复。
                tracker.mark_replied(friend_id, unreplied)
                self._heartbeat("ok", "对话已有本人回复，已跳过")
                return False

            action = self._policy_action(friend_id, friend_name)
            if action == "ignore":
                self._mark_terminal(tracker, friend_id, unreplied, "ignored")
                self._heartbeat("ok", "已按联系人策略忽略消息")
                return True
            self._heartbeat("processing", f"发现 {len(unreplied)} 条消息，正在合并连续消息")
            policy = getattr(self, "_policy", None)
            debounce = min(3.0, max(0.0, float(policy.get_debounce_seconds()))) if policy else 0
            if debounce:
                time.sleep(debounce)
                if self._state != State.RUNNING or self._stop_requested:
                    return False
                if not exact and not self._verify_before_send(friend_name):
                    self._heartbeat("warning", "无法复核当前对话，等待下一次扫描")
                    return False
                latest = self._listener.poll_messages(lock_partner=friend_name)
                if not latest or getattr(self._listener, "read_error", ""):
                    self._heartbeat("warning", "未能复核消息列表，等待下一次扫描")
                    return False
                if self._listener.chat_partner and not self._names_match(self._listener.chat_partner, friend_name):
                    return False
                if latest:
                    extra = tracker.diff(friend_id, latest, exact_text=exact)
                    if tracker.is_me_message(latest[-1]):
                        tracker.mark_replied(friend_id, unreplied + extra)
                        return False
                    extra = tracker.get_unreplied_friend_msgs(friend_id, [m for m in extra if tracker.is_friend_message(m)])
                    unreplied.extend(m for m in extra if m not in unreplied)
                    all_msgs = latest
            # A manual reply during debounce closes the earlier burst. Keep only
            # friend bubbles after the last outgoing bubble on the fresh screen.
            me_positions = [i for i, m in enumerate(all_msgs) if tracker.is_me_message(m)]
            if me_positions:
                from collections import Counter
                tail = Counter(tracker.fingerprint(m) for m in all_msgs[me_positions[-1] + 1:])
                retained, superseded = [], []
                for m in reversed(unreplied):
                    fp = tracker.fingerprint(m)
                    if tail[fp]:
                        retained.append(m)
                        tail[fp] -= 1
                    else:
                        superseded.append(m)
                if superseded:
                    tracker.mark_replied(friend_id, superseded)
                unreplied = list(reversed(retained))
                if not unreplied:
                    return False
            self._agent.auto_send = action == "auto" and self._state == State.RUNNING
            _sync_prefix(getattr(self._agent, "sender", None), policy)

            merged_content = tracker.merge_contents(unreplied)
            last = unreplied[-1]
            batch_msg = Message(
                sender=last.sender,
                content=merged_content,
                x=last.x,
                y=last.y,
                width=last.width,
                height=last.height,
                confidence=last.confidence,
            )

            print(f"\n📬 新消息 x{len(unreplied)} [{friend_name}]:")
            for m in unreplied:
                print(f"   · {display_text(m.content)}")
            if len(unreplied) > 1:
                print(f"   ↳ 合并回复")

            self._msg_received += len(unreplied)
            self._heartbeat("processing", f"收到 {len(unreplied)} 条消息，正在准备上下文")

            # 存入 JSONL 历史（统一存储层）
            try:
                self._memory_service.store.save_incoming_messages(friend_id, unreplied)
            except Exception as e:
                print(f"  ⚠️ 消息存入历史失败: {e}")

            self._update_friend_context(friend_name, batch_msg, friend_id)

            context_started = time.perf_counter()
            context = gather_context(self._memory_service, friend_id, friend_name, merged_content,
                                     self._knowledge, self._memory.get_style())
            history_context = context.get("history_context", [])
            memories = context.get("memories", [])
            profile_text = context.get("profile_text", "")
            knowledge = context.get("knowledge", [])
            style_context = context.get("style_context", {})
            self._emit("pipeline_stage", stage="context", friend_name=friend_name,
                       ms=(time.perf_counter() - context_started) * 1000)
            if self._state != State.RUNNING or self._stop_requested:
                return False
            action = self._policy_action(friend_id, friend_name)
            if action == "ignore":
                self._mark_terminal(tracker, friend_id, unreplied, "ignored")
                return True
            self._agent.auto_send = action == "auto"
            llm_started = time.perf_counter()
            self._agent.conversation_goal = self._goal_for(friend_id)
            self._heartbeat("processing", "正在生成回复")
            result = self._agent.process_message(
                batch_msg,
                memories=memories,
                profile_text=profile_text,
                history_context=history_context,
                screen_messages=all_msgs if not history_context else None,
                style_context=style_context,
                knowledge=knowledge,
            )

            result.update(policy_action=action, memories_used=memories, knowledge_used=knowledge)
            timings = result.setdefault("timings_ms", {})
            if not any(k in timings for k in ("llm", "llm_ms")):
                timings["llm_ms"] = (time.perf_counter() - llm_started) * 1000
            for stage in ("llm", "guard", "send"):
                self._emit("pipeline_stage", stage=stage, friend_name=friend_name, ms=timings.get(stage + "_ms", timings.get(stage, 0)))
            if result.get("status") in ("blocked", "skipped"):
                self._mark_terminal(tracker, friend_id, unreplied, result["status"])
            result["goal_used"] = self._agent.conversation_goal
            from agent.prompt import PromptBuilder
            recent = history_context or PromptBuilder.from_screen_messages(all_msgs)
            result["recent_history"] = [{"time":row.get("time",""),"sender":row.get("sender",""),
                                         "text":row.get("text",row.get("content",""))} for row in recent[-20:]]
            result["goal_consumed"] = self._finish_goal(friend_id, result.get("status"))

            # 回复成功或已生成 → 标记已回复，避免重复
            if result.get("status") == "needs_context" or (result.get("reply") and result.get("status") in ("sent", "generated")):
                tracker.mark_replied(friend_id, unreplied)

            self._after_reply(result, friend_name, friend_id, batch_msg, unreplied)
            self._heartbeat("ok", {"generated": "已生成草稿", "sent": "已发送回复",
                                    "failed": "回复生成或发送失败，请查看收件箱"}.get(
                                        result.get("status"), "已处理消息，请查看收件箱"))

            # 后台异步提取记忆 + 更新画像（不阻塞主流程）
            self._memory_service.submit_extract(friend_id, friend_name, unreplied)
            return True

        except Exception as e:
            self._heartbeat("warning", f"{type(e).__name__}，聊天扫描异常，正在重试")
            return False

    @staticmethod
    def _mark_terminal(tracker, friend_id, messages, reason):
        terminal = getattr(tracker, "mark_terminal", None)
        if terminal:
            terminal(friend_id, messages, reason=reason)
        else:
            tracker.mark_replied(friend_id, messages)

    def _goal_for(self, friend_id):
        if friend_id and friend_id == getattr(self, "goal_friend_id", None):
            return getattr(self, "conversation_goal", "")
        return ""

    def _finish_goal(self, friend_id, status):
        if self._goal_for(friend_id) and getattr(self, "goal_once", True) and status in ("sent", "generated"):
            self.conversation_goal = ""
            return True
        return False

    def _after_reply(self, result, friend_name, friend_id, msg, source_msgs=None):
        """发送后的收尾工作"""
        callback = getattr(self, "on_reply", None)
        if callback and result.get("status") in ("generated", "needs_context", "blocked", "sent", "failed"):
            callback({"friend_id": friend_id, "friend_name": friend_name, "incoming": msg.content,
                      "recent_history": result.get("recent_history", []), "goal": result.get("goal_used", ""),
                      "goal_consumed": result.get("goal_consumed", False),
                      **{key: result.get(key, "") for key in ("reply", "alternative", "clarification", "status", "guard_reason", "timings_ms", "memories_used", "knowledge_used", "policy_action", "model_used")}})
        if result.get("sent"):
            self._msg_replied += 1
            reply_text = result.get("reply", "")
            if reply_text:
                self._listener._dedup.add({"sender": "我", "content": reply_text})

        # 写入 JSONL 历史：自己的回复
        # 预览模式生成的候选回复不等于真实发言，不能写入聊天史或污染个人风格。
        if friend_id and result.get("reply") and result.get("status") == "sent":
            self._last_sent[friend_id] = time.monotonic()
            try:
                self._memory_service.store.save_reply(friend_id, result["reply"])
            except Exception:
                pass
            # Keep incremental analysis off the UI/LLM/send path.
            if self._background is None:
                self._background = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reply-style")
            def update_style():
                try:
                    from personal.style_analyzer import StyleAnalyzer
                    StyleAnalyzer().update_style({"sender": "me", "text": result["reply"]})
                except Exception:
                    pass
            self._background.submit(update_style)

        for m in (source_msgs or [msg]):
            self._listener._dedup.add(m)

        if friend_name:
            sender_type = "friend" if not ChatTracker.is_me_message(msg) else "me"
            self._memory_service.store.append_audit_log(friend_name, sender_type, msg.content)

    def _scan_sidebar(self):
        """扫描联系人列表，发现未读就切过去回复"""
        if not self._unread_detector or not self._switcher:
            print("⚠️ 未读检测器未初始化")
            return
        try:
            print("\n📋 [侧边栏扫描] 检测红点...")
            unread = self._unread_detector.detect_unread()
            if not unread:
                print("  ✅ 无未读消息")
            for contact in unread:
                name = contact["name"]
                if name in self._processed_contacts:
                    continue
                if name == self._listener.chat_partner:
                    continue

                print(f"\n🔔 未读: {name} ({contact.get('unread_count',1)}条)")
                self._switcher.switch_to(name, contact["y"], contact.get("red_dot_y"))
                time.sleep(0.8)

                # 切过去后扫聊天区
                self._scan_chat()
                self._processed_contacts.add(name)
                time.sleep(0.5)

        except Exception as e:
            print(f"⚠️ 侧边栏扫描异常: {e}")

    # ========== 好友上下文 ==========

    def _update_friend_context(self, friend_name: str, msg, friend_id: str = ""):
        """更新好友信息到 Agent"""
        if not friend_name or not self._memory:
            return

        if not friend_id:
            friend_id = self._friend_registry.ensure_friend(friend_name)

        # The dashboard may have changed the relation after startup. Resolve
        # by stable ID even if the WeChat remark has since changed.
        info = self._memory_service.store.get_friend_meta(friend_name, friend_id) if friend_id else {}
        self._agent.set_friend_info(friend_name, info or {})


def gather_context(service, friend_id, friend_name, query, knowledge_base=None, user_style=None):
    gather = getattr(service, "gather_reply_context", None)
    if callable(gather):
        result = gather(friend_id, friend_name, query, knowledge_base=knowledge_base,
                        user_style=user_style or {}, history_limit=20, style_history_limit=40)
        if isinstance(result, dict):
            return result
    history = service.get_chat_history(friend_id, limit=20)
    style_history = service.get_chat_history(friend_id, limit=40)
    memories = service.retrieve_and_rank(friend_id, query, limit=10)
    knowledge = []
    try:
        if knowledge_base:
            knowledge = knowledge_base.search(query, friend_id=friend_id, friend_name=friend_name, limit=4)
    except Exception:
        pass
    return {"history_context": history, "memories": memories, "knowledge": knowledge,
            "profile_text": service.get_profile_text(friend_id, friend_name),
            "style_context": service.get_style_context(friend_id=friend_id, friend_name=friend_name,
                history=style_history, memories=memories, user_style=user_style or {})}


def _sync_prefix(sender, policy):
    if sender is None or policy is None:
        return
    prefix = policy.get_outgoing_prefix()
    setter = getattr(sender, "set_outgoing_prefix", None)
    if setter:
        setter(prefix)
    elif hasattr(sender, "outgoing_prefix"):
        sender.outgoing_prefix = prefix


def _send_verified(friend_id, friend_name, text, storage_dir="storage", verifier=None, wechat=None, policy=None):
    from desktop.data import validate_friend_id
    from agent.reply_guard import ReplyGuard
    from wechat.sender import WeChatSender
    from history.storage import HistoryStorage
    from pathlib import Path
    try:
        validate_friend_id(friend_id)
        if not friend_name.strip() or not text.strip():
            return {"ok": False, "status": "blocked", "error": "联系人和草稿不能为空"}
        allowed, reason = ReplyGuard().check(text)
        if not allowed:
            return {"ok": False, "status": "blocked", "error": reason}
        if verifier is None:
            wechat = WeChatWindow()
            if not wechat.find() or not wechat.activate():
                return {"ok": False, "status": "failed", "error": "微信未连接"}
            # Re-read the current title, without accepting stale or partial names.
            listener = MessageListener()
            verifier = lambda expected: bool(wechat.activate()) and AgentRunner._names_match(
                listener.refresh_chat_partner(allow_stale=False), expected)
        if not verifier(friend_name):
            return {"ok": False, "status": "blocked", "error": "当前聊天标题与目标联系人不一致"}
        sender = WeChatSender()
        sender.set_wechat(wechat)
        sender.set_window_rect(wechat.get_rectangle())
        sender.set_pre_send_guard(verifier)
        _sync_prefix(sender, policy)
        if not sender.send(text, expected_name=friend_name):
            return {"ok": False, "status": "failed", "error": "微信发送未成功，请检查当前聊天和输入框"}
        try:
            storage = HistoryStorage(friend_id)
            target = Path(storage_dir).resolve() / "history" / (friend_id + ".jsonl")
            target.parent.mkdir(parents=True, exist_ok=True)
            storage._path = str(target)
            storage.save([{"sender": "me", "text": text, "time": time.strftime("%Y-%m-%d %H:%M:%S")}])
        except Exception:
            # Already delivered: never encourage a duplicate send after an IO error.
            return {"ok": True, "status": "sent", "error": "已发送，但聊天历史保存失败"}
        return {"ok": True, "status": "sent", "error": ""}
    except Exception as exc:
        return {"ok": False, "status": "failed", "error": f"{type(exc).__name__}: 草稿发送失败"}


def send_verified_draft(friend_id: str, friend_name: str, text: str, storage_dir="storage") -> dict:
    try:
        from context.contact_policy import ContactPolicyStore
        policy = ContactPolicyStore(storage_dir=storage_dir)
    except ImportError:
        policy = None
    return _send_verified(friend_id, friend_name, text, storage_dir, policy=policy)


# ========== 快速测试 ==========

if __name__ == "__main__":
    """
    测试 Runner（5秒自动停止）
    """
    import threading

    runner = AgentRunner(auto_send=False, listen_interval=2)

    # 10秒后自动停止
    def auto_stop():
        time.sleep(10)
        print("\n⏰ 测试时间到，自动停止...")
        runner.stop()

    timer = threading.Thread(target=auto_stop, daemon=True)
    timer.start()

    runner.start()
