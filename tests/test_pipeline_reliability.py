"""Track 1 regressions. All desktop/clipboard/OCR I/O is isolated from live WeChat."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from PIL import Image, ImageDraw
import pytest

from automation.keyboard import Keyboard
from context.contact_policy import ContactPolicyStore, is_group_chat
from context.context_guard import ContextGuard
from context.title_name_validator import TitleNameValidator
from listener.chat_tracker import ChatTracker
from listener.message_listener import MessageListener
from parser.bubble_parser import BubbleParser
from parser.message import Message
from parser.system_filter import SystemMessageFilter
from wechat.contact_list import ContactList
from wechat.identity_verifier import ChatIdentityVerifier
from wechat.ocr import OCRReader
from wechat.screenshot import ScreenCapture
from wechat.sender import WeChatSender
from wechat.window import WeChatWindow


def box(text, x=110, y=30, width=100, height=20):
    return [[[x, y], [x + width, y], [x + width, y + height], [x, y + height]], text, 0.99]


def message(text, y=10, sender="friend"):
    return Message(sender=sender, content=text, x=110, y=y)


@pytest.fixture(autouse=True)
def no_live_desktop(monkeypatch):
    import pyautogui
    import pyperclip
    for name in ("click", "moveTo", "hotkey", "press"):
        monkeypatch.setattr(pyautogui, name, Mock())
    monkeypatch.setattr(pyperclip, "copy", Mock())
    monkeypatch.setattr(pyperclip, "paste", Mock(return_value="previous"))
    monkeypatch.delenv("WECHAT_OUTGOING_PREFIX", raising=False)
    monkeypatch.delenv("WECHAT_SEND_HOTKEY", raising=False)
    monkeypatch.delenv("WECHAT_SAVE_DEBUG_SCREENSHOT", raising=False)
    monkeypatch.delenv("WECHAT_VERBOSE_CAPTURE", raising=False)


def test_shared_ocr_constructed_once_under_concurrency(monkeypatch):
    import wechat.ocr as module
    engines = []

    def construct():
        time.sleep(0.005)
        engine = object()
        engines.append(engine)
        return engine

    monkeypatch.setattr(module, "_shared_ocr", None)
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", SimpleNamespace(RapidOCR=construct))
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: OCRReader().ocr, range(24)))
    assert len(engines) == 1
    assert all(engine is results[0] for engine in results)


def test_shared_ocr_inference_serialized(monkeypatch):
    import wechat.ocr as module
    active, maximum = 0, 0
    lock = threading.Lock()

    def engine(image):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.002)
        with lock:
            active -= 1
        return [box("你好")], None

    monkeypatch.setattr(module, "_shared_ocr", engine)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: OCRReader().recognize_image(Image.new("RGB", (20, 20))), range(8)))
    assert maximum == 1
    assert results == [["你好"]] * 8


@pytest.mark.parametrize("source", [Image.new("RGBA", (20, 20)), np.zeros((20, 20, 3), dtype=np.uint8)])
def test_ocr_in_memory_and_legacy_paths(source):
    reader = OCRReader()
    reader._ocr = Mock(return_value=([box("你好")], None))
    assert reader.recognize_with_boxes_image(source)[0][1] == "你好"
    assert isinstance(reader._ocr.call_args.args[0], np.ndarray)
    assert reader._ocr.call_args.args[0].shape == (20, 20, 3)
    assert reader.recognize("legacy.png") == ["你好"]
    assert reader.recognize_with_boxes("legacy.png")[0][1] == "你好"


def test_ocr_error_state_and_strict_mode():
    reader = OCRReader()
    reader._ocr = Mock(side_effect=RuntimeError("failed"))
    assert reader.recognize_with_boxes_image(Image.new("RGB", (5, 5))) == []
    assert isinstance(reader.last_error, RuntimeError)
    with pytest.raises(RuntimeError):
        reader.recognize_image(Image.new("RGB", (5, 5)), raise_on_error=True)
    reader._ocr = Mock(return_value=(None, None))
    assert reader.recognize_with_boxes_image(Image.new("RGB", (5, 5))) == []
    assert reader.last_error is None


def make_listener():
    listener = MessageListener.__new__(MessageListener)
    listener._wechat = SimpleNamespace(ensure_connected=lambda: True, activate=lambda: True,
                                      get_rectangle=lambda: {"left": 0, "top": 0})
    listener._capture = SimpleNamespace(capture=Mock(return_value=Image.new("RGB", (400, 200), "white")), save=Mock())
    listener._ocr = SimpleNamespace(recognize_with_boxes_image=Mock(return_value=[box("你好")]), last_error=None)
    listener._parser = None
    listener.chat_partner = ""
    listener.reset_frame_cache()
    listener._read_title = Mock(return_value="Alice")
    return listener


def test_listener_cache_partner_resize_reset_and_copy():
    listener = make_listener()
    first = listener._poll("Alice")
    assert first[0].sender == "Alice"
    first[0].content = "caller mutation"
    assert listener._poll("Alice")[0].content == "你好"
    assert listener._ocr.recognize_with_boxes_image.call_count == 1
    listener._poll("Bob")
    assert listener._ocr.recognize_with_boxes_image.call_count == 2
    listener._capture.capture.return_value = Image.new("RGB", (500, 200), "white")
    listener._poll("Bob")
    assert listener._parser.chat_width == 500
    assert listener._ocr.recognize_with_boxes_image.call_count == 3
    listener.reset_frame_cache()
    listener._poll("Bob")
    assert listener._ocr.recognize_with_boxes_image.call_count == 4
    listener._capture.save.assert_not_called()


def test_listener_frame_change_and_debug_opt_in(monkeypatch):
    listener = make_listener()
    listener._poll("Alice")
    changed = Image.new("RGB", (400, 200), "white")
    ImageDraw.Draw(changed).rectangle((110, 30, 180, 50), fill="black")
    listener._capture.capture.return_value = changed
    monkeypatch.setenv("WECHAT_SAVE_DEBUG_SCREENSHOT", "1")
    listener._poll("Alice")
    assert listener._ocr.recognize_with_boxes_image.call_count == 2
    listener._capture.save.assert_called_once()
    assert listener._ocr.recognize_with_boxes_image.call_args.args[0] is changed


def test_listener_caches_empty_success_but_retries_ocr_failure():
    listener = make_listener()
    listener._ocr.recognize_with_boxes_image.return_value = []
    listener._ocr.last_error = RuntimeError("transient")
    assert listener._poll("Alice") == []
    listener._ocr.last_error = None
    assert listener._poll("Alice") == []
    assert listener._poll("Alice") == []
    assert listener._ocr.recognize_with_boxes_image.call_count == 2


def test_listener_disconnect_invalidates_previous_frame():
    listener = make_listener()
    listener._poll("Alice")
    listener._wechat.ensure_connected = lambda: False
    assert listener._poll("Alice") == []
    listener._wechat.ensure_connected = lambda: True
    listener._poll("Alice")
    assert listener._ocr.recognize_with_boxes_image.call_count == 2


def test_listener_unlocked_title_switch_and_failure_are_safe():
    listener = make_listener()
    assert listener._poll()[0].sender == "Alice"
    listener._read_title.return_value = "Bob"
    assert listener._poll()[0].sender == "Bob"
    listener._read_title.return_value = ""
    assert listener._poll() == []
    assert listener._frame_key is None
    listener._wechat.ensure_connected = lambda: False
    assert listener.refresh_chat_partner(allow_stale=False) == ""


def test_sidebar_failure_not_cached_and_stale_names_cleared():
    contacts = ContactList()
    image = Image.new("RGB", (380, 300))
    contacts._ocr = SimpleNamespace(recognize_with_boxes_image=Mock(return_value=[box("张三", 173, 65), box("星期五", 341, 65)]), last_error=None)
    assert "张三" in contacts.scan(image=image)
    contacts._ocr.last_error = RuntimeError("offline")
    assert contacts.scan(image=image, use_cache=False) == {}
    assert contacts.get_all() == {}
    contacts._ocr.last_error = None
    assert "张三" in contacts.scan(image=image)
    assert contacts._ocr.recognize_with_boxes_image.call_count == 3


@pytest.mark.parametrize("width", [190, 380, 570])
def test_sidebar_shared_image_cache_and_scaled_rows(width):
    contacts = ContactList()
    scale = width / 380
    raw = [box("张三", 173, 65), box("星期五", 341, 65, 35), box("下午吃饭吗", 173, 99)]
    raw = [[[[x * scale, y * scale] for x, y in entry[0]], *entry[1:]] for entry in raw]
    contacts._ocr = SimpleNamespace(recognize_with_boxes_image=Mock(return_value=raw), last_error=None)
    contacts._capture_sidebar = Mock(side_effect=AssertionError("duplicate capture"))
    image = Image.new("RGB", (width, 300))
    assert contacts.scan(image=image)["张三"] == {"y": 65 * scale, "preview": "下午吃饭吗"}
    contacts.scan(image=image)["张三"]["preview"] = "mutated"
    assert contacts.scan(image=image)["张三"]["preview"] == "下午吃饭吗"
    assert contacts._ocr.recognize_with_boxes_image.call_count == 1
    contacts.scan(image=image, use_cache=False)
    assert contacts._ocr.recognize_with_boxes_image.call_count == 2


def test_unread_uses_captured_sidebar():
    from wechat.unread_detector import UnreadDetector
    detector = UnreadDetector()
    image = Image.new("RGB", (380, 300))
    detector._capture_sidebar = Mock(return_value=image)
    detector._find_red_dots = Mock(return_value=[{"y": 70}])
    detector._contact_list.scan = Mock(return_value={"张三": {"y": 65, "preview": "你好"}})
    assert detector.detect_unread()[0]["name"] == "张三"
    detector._contact_list.scan.assert_called_once_with(image=image)
    detector._capture_sidebar.assert_called_once()


@pytest.fixture
def tracker(tmp_path):
    return ChatTracker(str(tmp_path / "tracker.json"))


def test_tracker_no_overlap_recovers_new_and_filters_seen(tracker):
    base = message("以前的一条消息")
    tracker.diff("a", [base])
    new = message("完全不同的新问题")
    assert tracker.diff("a", [new]) == [new]
    tracker.mark_replied("a", [new])
    assert tracker.diff("a", [base]) == []
    assert tracker.diff("a", [new]) == []


@pytest.mark.parametrize("overlap", [True, False])
@pytest.mark.parametrize("variant", ["我们什么时候认识的", "你知道我们什公时候认识的吗"])
def test_tracker_filters_fragments_and_variants_in_candidates(tracker, overlap, variant):
    base = message("你知道我们什么时候认识的吗")
    tracker.diff("a", [base])
    current = ([base] if overlap else []) + [message(variant, 80)]
    assert tracker.diff("a", current) == []


@pytest.mark.parametrize("jitter", ["今天晚上见面巴", "今天晚上见面吧啊", "今天晚上见面"])
def test_tracker_overlap_tolerates_one_edit(jitter):
    old = [{"sender": "friend", "content": "今天晚上见面吧"}]
    current = [{"sender": "friend", "content": jitter}, {"sender": "friend", "content": "新消息"}]
    assert ChatTracker._find_screen_overlap(old, current) == 1
    current[0]["sender"] = "other"
    assert ChatTracker._find_screen_overlap(old, current) == 0


def test_tracker_short_distinct_message_not_fuzzy_matched(tracker):
    tracker.diff("a", [message("在吗")])
    changed = message("好吗")
    assert tracker.diff("a", [changed]) == [changed]


def test_tracker_initial_latest_only_incoming_tail_and_persists(tracker):
    messages = [message("旧消息"), message("已回复", sender="me"), message("问题一", 30), message("问题二", 80)]
    assert tracker.diff("a", messages, allow_initial_latest=True) == messages[-2:]
    state = tracker._get_state("a")
    assert len(state["pending"]) == 2
    assert all(record["created_at"] > 0 for record in state["pending"])
    assert all(tracker.fingerprint(m) in state["seen"] for m in messages)
    restored = ChatTracker(tracker.cache_path)
    assert restored.diff("a", messages, allow_initial_latest=True) == []
    assert tracker.diff("b", messages) == []


@pytest.mark.parametrize("sender", ["me", "我"])
def test_initial_latest_ends_in_me_returns_nothing(tracker, sender):
    assert tracker.diff("a", [message("旧的"), message("回复", sender=sender)], allow_initial_latest=True) == []


def test_initial_latest_all_friend_and_terminal_clears_duplicates(tracker):
    incoming = [message("在吗"), message("在吗", 90)]
    assert tracker.diff("a", incoming, allow_initial_latest=True) == incoming
    tracker.mark_terminal("a", [incoming[0]], reason="policy_ignore")
    assert tracker._get_state("a")["pending"] == []
    assert tracker.all_marked_replied("a", incoming)
    assert tracker.diff("a", incoming) == []
    assert ChatTracker(tracker.cache_path)._get_state("a")["pending"] == []


def test_pending_ttl_and_legacy_missing_created_at(tracker):
    fresh = message("fresh")
    stale = message("stale")
    legacy = message("legacy")
    tracker.diff("a", [fresh, stale, legacy], allow_initial_latest=True)
    state = tracker._get_state("a")
    state["pending"][1]["created_at"] = time.time() - 301
    del state["pending"][2]["created_at"]
    for record in state["pending"]:
        record["last_attempt"] = 0
    assert [m.content for m in tracker.diff("a", [fresh, stale, legacy])] == ["fresh", "legacy"]
    assert len(state["pending"]) == 2
    assert tracker.fingerprint(stale) in state["last_replied"]


@pytest.mark.parametrize("fail_paste", [False, True])
def test_keyboard_restores_clipboard_even_on_failure(monkeypatch, fail_paste):
    import automation.keyboard as module
    copied = []
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    monkeypatch.setattr(module.pyperclip, "copy", copied.append)
    if fail_paste:
        monkeypatch.setattr(module.pyautogui, "hotkey", Mock(side_effect=RuntimeError("paste failed")))
    assert Keyboard().write("new") is (not fail_paste)
    assert copied == ["new", "previous"]


def test_keyboard_nontext_and_restore_failure_are_nonfatal(monkeypatch):
    import automation.keyboard as module
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    monkeypatch.setattr(module.pyperclip, "paste", Mock(side_effect=RuntimeError("non-text")))
    assert Keyboard().write("new")
    monkeypatch.setattr(module.pyperclip, "paste", lambda: "old")
    monkeypatch.setattr(module.pyperclip, "copy", Mock(side_effect=[None, RuntimeError("locked")]))
    assert Keyboard().write("new")


@pytest.mark.parametrize("hotkey", ["enter", "ctrl+enter"])
def test_send_hotkey_env_and_parameter(monkeypatch, hotkey):
    import pyautogui
    monkeypatch.setenv("WECHAT_SEND_HOTKEY", hotkey)
    assert Keyboard(interval=0).press_enter()
    if hotkey == "enter":
        pyautogui.press.assert_called_once_with("enter", _pause=False)
    else:
        pyautogui.hotkey.assert_called_once_with("ctrl", "enter", _pause=False)
    assert Keyboard(send_hotkey="enter").send_hotkey == "enter"
    with pytest.raises(ValueError):
        Keyboard(send_hotkey="space")


@pytest.mark.parametrize("prefix", WeChatSender.OUTGOING_PREFIXES)
def test_all_outgoing_prefixes_recognized(prefix):
    assert WeChatSender.is_auto_reply(prefix + "你好")
    assert WeChatSender.format_outgoing(prefix + "你好") == prefix + "你好"
    assert ChatTracker.is_me_message(message(prefix + "你好"))


@pytest.mark.parametrize("prefix", ["", "助手:", "[自动回复]:"])
def test_sender_configurable_prefix_and_fast_flow(monkeypatch, prefix):
    import wechat.sender as module
    sleeps = []
    monkeypatch.setattr(module.time, "sleep", sleeps.append)
    sender = WeChatSender(outgoing_prefix=prefix)
    sender._wechat = SimpleNamespace(ensure_connected=lambda: True, activate=lambda: True,
                                     get_rectangle=lambda: {"left": -500, "top": 10, "width": 1050})
    sender.set_pre_send_guard(lambda expected: expected == "张三")
    sender._input_is_empty = lambda: True
    sender.keyboard.write = Mock(return_value=True)
    sender.keyboard.press_enter = Mock(return_value=True)
    assert sender.send("你好", "张三")
    sender.keyboard.write.assert_called_once_with(prefix + "你好")
    assert sum(sleeps) < 0.45
    # One clean click for focus and one pre-send focus recheck, no double click.
    assert module.pyautogui.click.call_count == 2
    assert all(not call.args and not call.kwargs for call in module.pyautogui.click.call_args_list)
    assert module.pyautogui.moveTo.call_count == 2
    assert all(call.kwargs == {"duration": 0} for call in module.pyautogui.moveTo.call_args_list)


def test_sender_prefix_environment(monkeypatch):
    monkeypatch.setenv("WECHAT_OUTGOING_PREFIX", "")
    assert WeChatSender().outgoing_prefix == ""
    assert WeChatSender.format_outgoing("hi") == "hi"
    assert WeChatSender(outgoing_prefix="custom").outgoing_prefix == "custom"


@pytest.mark.parametrize("prefix", ["", "助手:"])
def test_sender_custom_prefix_handles_legacy_preformatted_callers(prefix):
    sender = WeChatSender(outgoing_prefix=prefix)
    sender._ensure_wechat_focus = lambda: True
    sender._click_input_area = lambda **kwargs: True
    sender._input_is_empty = lambda: True
    sender.set_pre_send_guard(lambda expected: True)
    sender.keyboard.write = Mock(return_value=True)
    sender.keyboard.press_enter = Mock(return_value=True)
    assert sender.send(WeChatSender.format_outgoing("你好"), "张三")
    sender.keyboard.write.assert_called_once_with(prefix + "你好")


@pytest.mark.parametrize("color", [(245, 245, 245), (45, 45, 45)])
def test_sender_uniform_draft_fast_path_excludes_button(monkeypatch, color):
    image = Image.new("RGB", (400, 115), color)
    ImageDraw.Draw(image).rectangle((300, 90, 350, 105), fill="black")
    monkeypatch.setattr(ScreenCapture, "capture", lambda self, region: image)
    sender = WeChatSender()
    sender.set_window_rect({"left": 0, "top": 0})
    assert sender._input_is_empty()
    assert sender._ocr is None


def test_sender_tiny_draft_requires_ocr_and_errors_fail_closed(monkeypatch):
    image = Image.new("RGBA", (400, 115), (245, 245, 245, 255))
    image.putpixel((20, 20), (0, 0, 0, 255))
    monkeypatch.setattr(ScreenCapture, "capture", lambda self, region: image)
    sender = WeChatSender()
    sender.set_window_rect({"left": 0, "top": 0})
    sender._ocr = SimpleNamespace(recognize_image=Mock(return_value=["draft"]))
    assert not sender._input_is_empty()
    assert sender._ocr.recognize_image.call_args.kwargs["raise_on_error"] is True
    sender._ocr.recognize_image.side_effect = RuntimeError("OCR offline")
    assert not sender._input_is_empty()


def test_negative_monitor_coordinates_and_capture(monkeypatch):
    import wechat.screenshot as module
    region = ScreenCapture.get_absolute_region({"left": -1200, "top": -800}, {"left": 50, "top": 60, "right": 300, "bottom": 400})
    assert region == (-1150, -740, -900, -400)
    grab = Mock(return_value=Image.new("RGB", (250, 340)))
    monkeypatch.setattr(module.sys, "platform", "win32")
    monkeypatch.setattr(module.ImageGrab, "grab", grab)
    assert ScreenCapture().capture(region).size == (250, 340)
    grab.assert_called_once_with(bbox=region, all_screens=True)
    with pytest.raises(ValueError):
        ScreenCapture.get_absolute_region({"left": 0, "top": 0}, {"left": 5, "top": 0, "right": 2, "bottom": 1})


def fake_window():
    return SimpleNamespace(title="WeChat", isActive=True, isMinimized=False,
                           left=-500, top=10, right=550, bottom=760, width=1050, height=750,
                           activate=Mock(), restore=Mock())


def test_window_reconnect_and_active_noop(monkeypatch):
    window = WeChatWindow()
    stale, live = object(), fake_window()
    window._window = stale
    window._uia_window = object()
    monkeypatch.setattr(window, "_matches", lambda w: w is live)
    import wechat.window as module
    monkeypatch.setattr(module.gw, "getAllWindows", lambda: [live])
    assert window.ensure_connected()
    assert window._window is live
    assert window._uia_window is None
    assert window.activate()
    live.activate.assert_not_called()
    live.isActive = False
    assert window.activate()
    live.activate.assert_called_once()


def test_window_health_calibration_and_missing_process(tmp_path, monkeypatch):
    window = WeChatWindow()
    window._window = fake_window()
    monkeypatch.setattr(window, "_matches", lambda w: True)
    path = tmp_path / "region.json"
    data = {"left": 380, "top": 96, "right": 1045, "bottom": 538, "window_size": "1050x750"}
    path.write_text(json.dumps(data), encoding="utf-8")
    health = window.get_health(str(path))
    assert health["running"] and health["title"] == "WeChat" and health["error"] == ""
    assert health["rect"]["left"] == -500
    assert health["calibration"]["saved_window_size"] == [1050, 750]
    assert health["calibration"]["size_matches"] is True
    window._window.width = 1200
    assert window.get_health(str(path))["calibration"]["size_matches"] is False
    path.write_text("broken", encoding="utf-8")
    assert "calibration" in window.get_health(str(path))["error"]
    path.unlink()
    assert not window.get_health(str(path))["calibration"]["exists"]
    monkeypatch.setattr(window, "ensure_connected", lambda: False)
    health = window.get_health(str(path))
    assert health["running"] is False and health["rect"] is None


def test_switcher_proportional_click_and_red_dot_fallback(monkeypatch):
    import wechat.contact_switcher as module
    switcher = module.ContactSwitcher()
    switcher.set_window_rect({"left": -800, "top": 50})
    monkeypatch.setattr(module, "SIDEBAR_REGION", {"left": 0, "top": 50, "right": 200, "bottom": 400})
    sleep = Mock()
    monkeypatch.setattr(module.time, "sleep", sleep)
    assert switcher.switch_to("张三", red_dot_y=60)
    assert module.pyautogui.moveTo.call_args.args == (-690, 160)
    sleep.assert_called_once_with(0.25)
    assert switcher.switch_to("张三", contact_y=40, red_dot_y=60)
    assert module.pyautogui.moveTo.call_args.args == (-690, 140)
    assert switcher.switch_to("张三") is False


@pytest.mark.parametrize("expected,title,ok", [
    ("张三", "张三", True), ("张三", "张三工作", False), ("妈妈", "妈妈群", False),
    ("大学同学...", "大学同学张三", True), ("大学同学…", "大学同学张三", True),
    ("张三...", "张三工作", False), ("大学同学...", "我的大学同学", False), ("", "", False),
])
def test_identity_exact_or_explicit_safe_truncation(expected, title, ok):
    verifier = ChatIdentityVerifier()
    verifier.set_window_rect({"left": 0, "top": 0})
    verifier._capture.capture = lambda region: Image.new("RGB", (10, 10))
    verifier._ocr.recognize_image = lambda image: [title]
    assert verifier.verify(expected) is ok


@pytest.mark.parametrize("mode,color,sender", [("RGB", (45, 45, 45), "friend"), ("RGBA", (45, 45, 45, 255), "friend"), ("RGBA", (30, 65, 35, 255), "me")])
def test_bubble_dark_and_rgba(mode, color, sender):
    parser = BubbleParser(400)
    image = Image.new(mode, (400, 200), color)
    assert parser.parse([box("晚上好")], image)[0].sender == sender


def test_bubble_center_fallback_and_same_line_order():
    parser = BubbleParser(400)
    assert parser._classify({"x": 150, "w": 120}) == "me"
    assert parser._classify({"x": 110, "w": 30}) == "friend"
    items = [box("右边", 150, 29, 30), box("左边", 110, 31, 30)]
    assert parser.parse(items)[0].content == "左边 右边"


@pytest.mark.parametrize("text", ["666", "200", "1", "5.20", "帮我转发一下", "这个值得收藏", "请复制给我", "多选题怎么做"])
def test_valid_numeric_and_menu_words_survive(text):
    filt = SystemMessageFilter()
    assert not filt.is_noise_content(text)
    assert not filt.should_skip({"text": text, "x": 100, "w": 60}, 400)


@pytest.mark.parametrize("text", ["00:00", '5"', '12"', "！！", "复制", "转发", "收藏", "多选"])
def test_system_noise_still_filtered(text):
    assert SystemMessageFilter().is_noise_content(text)


def test_known_names_priority_and_editable_blacklist(tmp_path):
    (tmp_path / "name_map.json").write_text(json.dumps({"妈": "mom", "Alex_Chen": "alex"}), encoding="utf-8")
    validator = TitleNameValidator(str(tmp_path))
    assert validator.validate("妈") == (True, "known")
    assert validator.validate("Alex_Chen") == (True, "known")
    assert validator.pick_best(["这是一个很长的标题", "妈"]) == "妈"
    assert validator.is_auto_reply_allowed("妈")
    assert not validator.is_auto_reply_allowed("微信团队")
    assert validator.is_auto_reply_allowed("项目组(3)")
    assert validator.is_group_chat("项目组(3)")
    assert validator._policy_store.effective_action("g", "项目组(3)", True) == "draft"
    store = ContactPolicyStore(str(tmp_path))
    data = store.load()
    data["blacklist"] = ["妈"]
    store.save(data)
    assert not validator.is_auto_reply_allowed("妈")
    assert validator.is_auto_reply_allowed("微信团队")


@pytest.mark.parametrize("left,right,ok", [("a", "a", True), ("a", "b", False), ("", "a", False), ("a", "", False), (None, None, False), ("../a", "../a", False), ([], [], False)])
def test_memory_guard_requires_valid_matching_identity(left, right, ok):
    assert ContextGuard.verify_memory(left, right) is ok


@pytest.mark.parametrize("name,expected", [("讨论群", True), ("项目(3)", True), ("项目（12）", True), ("项目(2)", False), ("项目(0)", False), ("张三", False), ("群聊(2)", True), ("", False)])
def test_group_detection(name, expected):
    assert is_group_chat(name) is expected
    assert ContactPolicyStore.is_group_chat(name) is expected


def test_policy_defaults_persistence_atomic_and_cache(tmp_path, monkeypatch):
    import context.contact_policy as module
    store = ContactPolicyStore(str(tmp_path))
    assert store.get_debounce_seconds() == 0.8
    assert store.get_outgoing_prefix() == "[自动回复]:"
    original = store.load()
    original["blacklist"].clear()
    assert "微信团队" in store.load()["blacklist"]
    write = Mock(wraps=module.write_json_atomic)
    monkeypatch.setattr(module, "write_json_atomic", write)
    result = store.set_contact_policy("alice", "draft", 12, "work")
    assert result == {"friend_id": "alice", "mode": "draft", "cooldown_seconds": 12,
                      "notes": "work", "is_group": False, "is_blacklisted": False}
    write.assert_called_once()
    # A second store is representative of UI edits in another component.
    other = ContactPolicyStore(str(tmp_path))
    other.set_contact_policy("alice", "auto")
    assert store.get_contact_policy("alice")["mode"] == "auto"
    assert store.get_contact_policy("alice")["notes"] == "work"
    read = Mock(wraps=json.load)
    monkeypatch.setattr(module.json, "load", read)
    store.load()
    store.load()
    read.assert_not_called()
    os.unlink(store.path)
    assert store.get_contact_policy("alice")["mode"] == "inherit"


@pytest.mark.parametrize("patch", [
    {"default_mode": "bad"}, {"group_default_mode": "inherit"}, {"outgoing_prefix": None},
    {"debounce_seconds": -1}, {"debounce_seconds": float("nan")}, {"debounce_seconds": True},
    {"quiet_hours": {"start": "24:00"}}, {"quiet_hours": {"enabled": "yes"}},
    {"blacklist": "微信团队"}, {"contacts": {"a": {"mode": "bad"}}},
    {"contacts": {"a": {"cooldown_seconds": -1}}}, {"contacts": {"a": {"notes": 3}}},
])
def test_policy_invalid_data_does_not_overwrite(tmp_path, patch):
    store = ContactPolicyStore(str(tmp_path))
    store.save(store.load())
    with open(store.path, encoding="utf-8") as stream:
        before = stream.read()
    with pytest.raises(ValueError):
        store.save(store.load() | patch)
    with open(store.path, encoding="utf-8") as stream:
        assert stream.read() == before


@pytest.mark.parametrize("hour,minute,expected", [(22, 59, False), (23, 0, True), (0, 0, True), (6, 59, True), (7, 0, False)])
def test_policy_overnight_quiet_boundaries(tmp_path, hour, minute, expected):
    store = ContactPolicyStore(str(tmp_path))
    data = store.load()
    data["quiet_hours"]["enabled"] = True
    store.save(data)
    assert store.is_quiet_hours(datetime(2026, 12, 12, hour, minute)) is expected


def test_policy_actions_precedence_and_quiet_hours(tmp_path, monkeypatch):
    store = ContactPolicyStore(str(tmp_path))
    assert store.effective_action("a", "张三", True) == "auto"
    assert store.effective_action("a", "张三", False) == "draft"
    assert store.effective_action("g", "项目(3)", True) == "draft"
    store.set_contact_policy("g", "auto")
    assert store.effective_action("g", "项目(3)", False) == "auto"
    store.set_contact_policy("a", "ignore")
    assert store.effective_action("a", "张三", True) == "ignore"
    store.set_contact_policy("sys", "auto")
    assert store.effective_action("sys", "微信团队", True) == "ignore"
    monkeypatch.setattr(store, "is_quiet_hours", lambda now=None: True)
    assert store.effective_action("g", "项目(3)", True) == "draft"
    assert store.effective_action("a", "张三", True) == "ignore"


def test_policy_concurrent_updates_across_instances(tmp_path):
    stores = [ContactPolicyStore(str(tmp_path)) for _ in range(8)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda i: stores[i].set_contact_policy(f"friend_{i}", "draft"), range(8)))
    assert len(stores[0].load()["contacts"]) == 8


def test_policy_daytime_disabled_and_equal_ranges(tmp_path):
    store = ContactPolicyStore(str(tmp_path))
    assert not store.is_quiet_hours(datetime(2026, 12, 12, 23))
    data = store.load()
    data["quiet_hours"] = {"enabled": True, "start": "09:00", "end": "17:00"}
    store.save(data)
    assert store.is_quiet_hours(datetime(2026, 12, 12, 9))
    assert not store.is_quiet_hours(datetime(2026, 12, 12, 17))
    data["quiet_hours"]["end"] = "09:00"
    store.save(data)
    assert not store.is_quiet_hours(datetime(2026, 12, 12, 9))


def test_policy_failed_atomic_write_retains_disk_and_cache(tmp_path, monkeypatch):
    import context.contact_policy as module
    store = ContactPolicyStore(str(tmp_path))
    store.set_contact_policy("a", "draft")
    monkeypatch.setattr(module, "write_json_atomic", Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError):
        store.set_contact_policy("a", "auto")
    assert store.get_contact_policy("a")["mode"] == "draft"
    assert ContactPolicyStore(str(tmp_path)).get_contact_policy("a")["mode"] == "draft"


def test_policy_corrupt_file_fails_closed(tmp_path):
    store = ContactPolicyStore(str(tmp_path))
    store.save(store.load())
    with open(store.path, "w", encoding="utf-8") as stream:
        stream.write("broken json")
    with pytest.raises(ValueError):
        store.effective_action("a", "张三", True)
    assert not TitleNameValidator(str(tmp_path)).is_auto_reply_allowed("张三")


def test_verbose_capture_is_opt_in(monkeypatch, capsys):
    parser = BubbleParser(400)
    parser.parse([box("你好")])
    reader = OCRReader()
    reader._ocr = lambda source: ([box("你好")], None)
    reader.recognize_image(Image.new("RGB", (30, 30)))
    assert capsys.readouterr().out == ""
    monkeypatch.setenv("WECHAT_VERBOSE_CAPTURE", "1")
    parser.parse([box("你好")])
    reader.recognize_image(Image.new("RGB", (30, 30)))
    assert "OCR" in capsys.readouterr().out
