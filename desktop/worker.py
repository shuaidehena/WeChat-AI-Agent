"""Private subprocess bridge. Receives one JSON request on stdin."""
from __future__ import annotations

import _thread
import json
import os
import runpy
import sys
import threading
from pathlib import Path

from desktop.data import ROOT
from desktop.tasks import PREFIX
from desktop.progress import ProfileProgress, ProfileDeadlineError, TaskProgress
from desktop.control import control_lines

ROOT = Path(os.environ.get("WECHAT_DESKTOP_ROOT", str(ROOT))).resolve()

runner = None
cancelled = threading.Event()
_emit_lock = threading.Lock()


def emit(kind, **data):
    with _emit_lock:
        sys.stdout.write("\n" + PREFIX + json.dumps({"kind": kind, **data}, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def watch_stop(lines=None):
    for line in (control_lines(sys.stdin) if lines is None else lines):
        if line.strip() == "stop":
            break
        command = line.strip()
        try:
            if runner and command in ("pause", "resume"):
                getattr(runner, command)()
                emit("agent_state", state="PAUSED" if command == "pause" else "RUNNING")
            elif runner and command == "reload_policy":
                reload_policy = getattr(runner, "reload_policy", None)
                if reload_policy:
                    reload_policy()
            elif runner and command.startswith("set_goal:"):
                goal = json.loads(command.split(":", 1)[1])
                runner.conversation_goal = str(goal.get("goal", goal.get("text", "")))
                runner.goal_friend_id = str(goal.get("friend_id", ""))
                runner.goal_once = bool(goal.get("once", True))
            elif runner and command.startswith("send_draft:"):
                runner.queue_draft(**json.loads(command.split(":", 1)[1]))
        except Exception:
            emit("error", text="实时控制命令无效")
    # EOF means the controller disappeared; never leave an orphan sender.
    cancelled.set()
    if runner:
        # Disable sending before interrupting a blocking LLM request.
        runner._stop_requested = True
        runner.auto_send = False
        if getattr(runner, "_agent", None):
            runner._agent.auto_send = False
    _thread.interrupt_main()


def profile_progress():
    from llm.config import llm_config
    config = llm_config.get("profile") if hasattr(llm_config, "get") else None
    return ProfileProgress(emit, model_limit=getattr(config, "profile_timeout", 30))


def run(request):
    global runner
    operation = request["operation"]
    if operation == "send_draft":
        from system.runner import send_verified_draft
        emit("draft_sent", **send_verified_draft(request["friend_id"], request["friend_name"], request["text"], str(ROOT / "storage")))
    elif operation == "batch_extract":
        emit("stage", stage="extract", text="正在批量提取聊天记录")
        from tools.batch_history_collector import main as batch_main
        from history.source import WeChatDBError
        args = ["--no-profiles"]
        if request.get("account_dir"):
            args.extend(["--account-dir", request["account_dir"]])
        summary = {}
        code = batch_main(args, report=lambda text: emit("stage", stage="batch", text=text),
                          summary=summary)
        if code == 130:
            raise KeyboardInterrupt
        if code:
            if summary:
                raise WeChatDBError(f"已提取 {summary['success']} 个会话，跳过 {summary['skipped']} 个，失败 {summary['failed']} 个。请查看日志，按微信内部 ID 重试失败的会话")
            raise WeChatDBError("无法读取侧边栏，请先打开微信主窗口并切到聊天列表")
        emit("extract_result", batch=True, **summary)
    elif operation == "knowledge_import":
        from knowledge.base import PersonalKnowledgeBase
        emit("stage", stage="index", text="正在索引个人知识")
        result = PersonalKnowledgeBase().import_all()
        emit("knowledge_result", result=result)
    elif operation == "test_llm":
        from llm.client import LLMClient
        emit("llm_result", **LLMClient().test_connection(task=request.get("task", "chat"), timeout=12.0))
    elif operation == "extract":
        progress = TaskProgress(emit, timing_kind="extract_timing")
        progress("initialize", "准备聊天提取工具")
        from tools.history_collector import HistoryCollector
        collector = HistoryCollector(progress=progress)
        collector.collect(contact_name=request.get("name") or None,
                          wxid=request.get("wxid") or None,
                          account_dir=request.get("account_dir") or None)
        progress.finish("聊天提取完成")
        emit("result", friend_id=collector.friend_id, path=collector.save_path(), **collector.summary)
    elif operation in ("try_draft", "retry_draft", "replay_draft"):
        from desktop.drafts import generate
        from history.source import WeChatDBError
        try:
            drafts = generate(request, ROOT)
        except ValueError as exc:
            raise WeChatDBError(str(exc)) from exc
        emit("draft_result", drafts=drafts)
    elif operation == "agent":
        emit("stage", stage="initialize", text="正在加载微信监听模块")
        from system.runner import AgentRunner
        from wechat.window import WeChatWindow
        window = WeChatWindow()
        if not window.find():
            raise RuntimeError(window.find_error)
        runner = AgentRunner(auto_send=bool(request.get("send", False)),
                             listen_interval=float(request.get("interval", 2)))
        runner.conversation_goal = str(request.get("goal", ""))
        runner.goal_friend_id = request.get("goal_friend_id", "")
        runner.goal_once = request.get("goal_once", True)
        runner.on_reply = lambda result: emit("reply_preview", **result)
        def forward(event):
            event = dict(event)
            kind = event.pop("kind")
            if kind == "agent_ready":
                emit("stage", stage="listening", text="正在监听微信消息")
                emit("agent_state", state="RUNNING", **event)
            else:
                emit(kind, **event)
        runner.on_event = forward
        emit("stage", text="正在初始化助手；首次加载可能较慢…")
        try:
            runner.start()
        finally:
            if runner._state.value != "STOPPED":
                runner.stop()
    elif operation == "friend_profile":
        progress = profile_progress()
        progress("initialize", "准备画像功能")
        from history.source import WeChatDBError
        from llm.config import llm_config
        from memory.profile_builder import ProfileBuilder
        from desktop.data import validate_friend_id
        friend_id = request.get("friend_id", "")
        try:
            validate_friend_id(friend_id)
        except ValueError as exc:
            raise WeChatDBError("请先选择已提取聊天记录的联系人") from exc
        error = llm_config.validate("profile")
        if error:
            raise WeChatDBError(error)
        builder = ProfileBuilder(friend_id, request.get("name", ""), progress=progress)
        profile = builder.update_profile()
        if profile is None:
            if getattr(builder, "last_error", ""):
                raise WeChatDBError(builder.last_error + "；原有好友画像已保留")
            raise WeChatDBError("画像未生成：消息不足，或模型未返回有效结果；原有画像保留")
        progress.finish()
        emit("profile_result", friend_id=friend_id, text="好友画像已更新",
             coverage=getattr(profile, "history_coverage", {}))
    elif operation == "personal_profile":
        progress = profile_progress()
        progress("initialize", "准备个人画像功能")
        from history.source import WeChatDBError
        from personal.history_reader import HistoryReader
        from personal.style_analyzer import StyleAnalyzer
        from personal.style_storage import StyleStorage
        from llm.config import llm_config
        progress("read_history", "读取各联系人中本人发送的消息")
        collected = HistoryReader().collect()
        if not collected["my_messages"]:
            raise WeChatDBError("没有可用的本人消息，请先提取聊天记录；已有个人画像不会被覆盖")
        use_llm = bool(request.get("use_llm", True))
        if use_llm:
            error = llm_config.validate("profile")
            if error:
                raise WeChatDBError(error)
        progress("prepare", f"准备分析 {len(collected['my_messages'])} 条本人消息")
        analyzer = StyleAnalyzer(use_llm=use_llm)
        analyzer.progress = progress
        analyzer.cache_dir = ROOT / "storage/personal/analysis_cache"
        try:
            style = analyzer.analyze(collected["my_messages"], history_for_examples=collected["all_history"])
        except ValueError as exc:
            raise WeChatDBError(f"{exc}，原有个人画像已保留") from exc
        if not style.message_count:
            raise WeChatDBError("没有可分析的本人有效消息；原有个人画像已保留")
        style.sources = collected["sources"]
        style.raw_count = collected["raw_count"]
        style.files_read = collected["files_read"]
        progress("save", "保存个人聊天画像")
        if not StyleStorage().save(style, stats_only=not use_llm):
            raise WeChatDBError("个人画像保存失败")
        progress.finish()
        emit("personal_result", text="个人画像已更新", message_count=style.message_count,
             coverage={key: value for key, value in getattr(style, "analysis_coverage", {}).items()
                       if key in ("messages", "contacts", "batches", "merge_levels", "cache_hits")},
             mode="模型归纳" if use_llm else "仅本地统计")
    elif operation == "calibrate":
        from wechat.window import WeChatWindow
        window = WeChatWindow()
        if not window.find():
            raise RuntimeError(window.find_error)
        config = ROOT / "config/chat_region.json"
        before = config.stat().st_mtime_ns if config.exists() else None
        emit("stage", text="请在校准窗口中按提示框选聊天区域")
        runpy.run_path(str(ROOT / "tools/region_selector.py"), run_name="__main__")
        if not config.exists() or config.stat().st_mtime_ns == before:
            from history.source import WeChatDBError
            raise WeChatDBError("本次未保存新的校准区域，可重新打开校准工具")
    else:
        raise ValueError("不支持的操作")


def main():
    os.chdir(ROOT)
    commands = control_lines(sys.stdin)
    request = json.loads(next(commands))
    try:
        threading.Thread(target=watch_stop, args=(commands,), daemon=True).start()
        if cancelled.is_set():
            return 130
        run(request)
        if cancelled.is_set():
            return 130
        emit("done")
        return 0
    except KeyboardInterrupt:
        emit("stage", text="任务已停止")
        return 130
    except Exception as exc:
        # Third-party exceptions can contain request headers or API credentials.
        # Only known local errors are returned verbatim.
        from history.source import WeChatDBError, ContactLookupError
        message = str(exc) if isinstance(exc, (WeChatDBError, ProfileDeadlineError, FileNotFoundError, PermissionError)) else f"{type(exc).__name__}：操作失败，请检查依赖、微信登录状态或模型设置"
        if isinstance(exc, RuntimeError) and str(exc).startswith(("未检测到微信", "检测到多个微信", "无法激活微信")):
            message = str(exc)
        details = {"candidates": exc.candidates} if isinstance(exc, ContactLookupError) else {}
        emit("error", text=message, **details)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
