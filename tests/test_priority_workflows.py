"""Regression coverage for profile preservation, review and contact-specific drafts."""
import json
from types import SimpleNamespace

import pytest

from desktop.drafts import generate
from memory.person_model import empty_model, validate_model
from memory.profile_reviews import reviewed_model, load_reviews, save_review
from utils.atomic_io import write_json_atomic


def test_stats_and_restore_keep_model_and_evidence(tmp_path):
    from personal.style_schema import PersonalStyle
    from personal.style_storage import StyleStorage
    store = StyleStorage(str(tmp_path / "style.json"))
    original = PersonalStyle(model_version=2, summary="原画像", my_global_style={"summary": "短句"},
                             evidence=[{"id": "e1"}], message_count=3)
    assert store.save(original)
    assert store.save(PersonalStyle(message_count=7, avg_length=8))
    refreshed = store.load()
    assert (refreshed.model_version, refreshed.my_global_style, refreshed.evidence) == (2, original.my_global_style, original.evidence)
    assert refreshed.summary == "原画像" and refreshed.message_count == 7
    store.restore_previous()
    assert store.load().message_count == 3


def test_wrong_process_and_ambiguous_windows_are_rejected(monkeypatch):
    import psutil
    import win32process
    import wechat.window as module
    windows = [SimpleNamespace(title="微信助手 · 本地控制台", _hWnd=1),
               SimpleNamespace(title="微信", _hWnd=2)]
    monkeypatch.setattr(module.gw, "getAllWindows", lambda: windows)
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda handle: (1, handle))
    monkeypatch.setattr(psutil, "Process", lambda pid: SimpleNamespace(name=lambda: "python.exe" if pid < 3 else "Weixin.exe"))
    target = module.WeChatWindow()
    assert not target.find()
    windows.append(SimpleNamespace(title="微信", _hWnd=3))
    assert target.find()
    windows.append(SimpleNamespace(title="Weixin", _hWnd=4))
    assert not target.find() and not target.activate()


def test_input_click_and_paste_path_uses_verified_window(monkeypatch):
    import wechat.sender as module
    trace = []
    sender = module.WeChatSender()
    focus = SimpleNamespace(is_running=lambda: True, activate=lambda: False, get_rectangle=lambda: {"width": 80})
    sender.set_wechat(focus)
    sender.set_pre_send_guard(lambda name: name == "测试对象")
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    monkeypatch.setattr(module.ScreenCapture, "get_absolute_region", lambda *args: (10, 10, 50, 40))
    monkeypatch.setattr(module.ScreenCapture, "capture", lambda *args: object())
    monkeypatch.setattr(module.pyautogui, "moveTo", lambda *args, **kwargs: None)
    monkeypatch.setattr(module.pyautogui, "click", lambda: trace.append("click"))
    sender.keyboard = SimpleNamespace(write=lambda value: trace.append(value) or True,
                                      press_enter=lambda: trace.append("enter") or True)
    def fail_ocr(*args, **kwargs):
        raise ValueError("模拟识别失败")
    sender._ocr = SimpleNamespace(recognize_image=fail_ocr)
    assert not sender.send("测试", "测试对象") and not trace
    focus.activate = lambda: True
    assert not sender.send("测试", "测试对象") and "enter" not in trace
    sender._ocr.recognize_image = lambda image, raise_on_error: []
    assert sender.send("测试", "测试对象")
    assert trace[-3:] == ["[自动回复]:测试", "click", "enter"]


def test_goal_is_contact_scoped_and_only_consumed_after_success():
    from system.runner import AgentRunner
    runner = AgentRunner.__new__(AgentRunner)
    runner.goal_friend_id = "a"
    runner.conversation_goal = "约时间"
    runner.goal_once = True
    assert runner._goal_for("b") == ""
    runner._finish_goal("b", "generated")
    runner._finish_goal("a", "needs_context")
    assert runner._goal_for("a") == "约时间"
    runner._finish_goal("a", "generated")
    assert runner._goal_for("a") == ""
    runner.goal_once = False
    runner.conversation_goal = "问候"
    runner._finish_goal("a", "sent")
    assert runner._goal_for("a") == "问候"


def model_fixture():
    model = empty_model()
    model["person_profile"] = {"note": {"statement": "有分享日程的习惯", "judgment_type": "推测",
                              "confidence": "低", "evidence_ids": ["e1"]}}
    model["evidence"] = [{"id": "e1", "source_id": "a:2", "time": "2026-10-01", "sender": "friend", "quote": "明天到"}]
    return model


@pytest.mark.parametrize("change", ["plain_fact", "extra_metadata", "extra_root"])
def test_claims_cannot_bypass_evidence_format(change):
    data = model_fixture()
    if change == "plain_fact":
        data["relationship_profile"]["details"] = ["没有证据的关系"]
    elif change == "extra_metadata":
        data["person_profile"]["note"]["bonus"] = "没有证据"
    else:
        data["relationship_notes"] = "没有证据"
    with pytest.raises(ValueError):
        validate_model(data, {"a:2": {"text": "明天到", "time": "2026-10-01", "sender": "friend"}})


def test_owner_feedback_persists_and_applies_only_to_that_contact(tmp_path):
    p = tmp_path / "a.json"
    model = model_fixture()
    save_review(p, "有分享日程的习惯", "不准确", "只是那一次")
    result = reviewed_model(model, load_reviews(p))
    assert "note" not in result["person_profile"]
    assert result["owner_feedback"]["有分享日程的习惯"]["note"] == "只是那一次"
    assert not load_reviews(tmp_path / "b.json")
    assert "note" in model["person_profile"]


def test_replay_filters_actual_reply_and_later_evidence_before_model_call(tmp_path, monkeypatch):
    from llm.client import LLMClient
    records = [("2026-10-04", "me", "未来真实回答"), ("2026-10-01", "friend", "明天到"),
               ("2026-10-03", "friend", "周末呢"), ("", "me", "日期未知"),
               ("2026-10-03", "me", "同时刻无法排序")]
    path = tmp_path / "storage/history/a.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("\n".join(json.dumps(dict(zip(("time", "sender", "text"), row))) for row in records), encoding="utf-8")
    model = model_fixture()
    model["evidence"].append({"id": "e2", "source_id": "a:1", "time": records[0][0], "sender": "me", "quote": records[0][2]})
    model["important_memories"] = [{**model["person_profile"]["note"], "statement": "未来真实回答", "evidence_ids": ["e2"]}]
    model["person_profile"]["note"]["extra"] = "额外泄漏"
    for filename in ("a.json", "backup/a-previous.json"):
        write_json_atomic(str(tmp_path / "storage/profiles" / filename), model)
    prompts = []
    def fake_chat(self, prompt, task):
        prompts.append(prompt)
        return json.dumps({"reply": "周六呢", "alternative": "", "needs_context": False, "clarification": ""})
    monkeypatch.setattr(LLMClient, "chat", fake_chat)
    result = generate({"operation": "replay_draft", "friend_id": "a", "friend_name": "测试对象",
                       "chosen": ("2026-10-03", "周末呢")}, tmp_path)
    assert result["actual"] == "未来真实回答" and len(prompts) == 2
    for prompt in prompts:
        assert "明天到" in prompt and "有分享日程的习惯" in prompt
        assert all(term not in prompt for term in ("未来真实回答", "日期未知", "同时刻无法排序", "额外泄漏"))

def test_stats_only_keeps_legacy_model_summary(tmp_path):
    from personal.style_schema import PersonalStyle
    from personal.style_storage import StyleStorage
    store = StyleStorage(tmp_path / "style.json")
    assert store.save(PersonalStyle(summary="旧版归纳", tone=["平和"], message_count=4))
    assert store.save(PersonalStyle(summary="本地自动摘要", message_count=9), stats_only=True)
    saved = store.load()
    assert (saved.summary, saved.tone, saved.message_count) == ("旧版归纳", ["平和"], 9)


def test_no_real_claim_even_with_valid_evidence_is_rejected():
    model = model_fixture()
    model["person_profile"] = {"unused": []}
    with pytest.raises(ValueError):
        validate_model(model, {"a:2": {"text": "明天到", "time": "2026-10-01", "sender": "friend"}})


def test_try_draft_uses_owner_identity_and_corrections_and_returns_context(tmp_path, monkeypatch):
    from llm.client import LLMClient
    storage = tmp_path / "storage"
    path = storage / "history/a.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"sender":"我", "text":"旧的问候", "time":"2026-10-04"}), encoding="utf-8")
    write_json_atomic(str(storage / "profile.json"), {"name":"虚构本人"})
    profile = storage / "profiles/a.json"
    model = model_fixture()
    model["relationship_profile"]["unsupported"] = "没有引用的旧结论"
    write_json_atomic(str(profile), model)
    save_review(profile, "有分享日程的习惯", "不准确", "只发生过一次")
    captured = []
    def fake_chat(self, prompt, task):
        captured.append(prompt)
        return json.dumps({"reply":"周末见","alternative":"","needs_context":False,"clarification":""})
    monkeypatch.setattr(LLMClient, "chat", fake_chat)
    result = generate({"operation":"try_draft", "friend_id":"a", "friend_name":"虚构甲",
                       "incoming":"周末有空吗"}, tmp_path)["草稿"]
    assert result["recent_history"][0]["sender"] == "me" and result["reply"] == "周末见"
    assert all(x in captured[0] for x in ("旧的问候", "虚构本人", "只发生过一次", "周末有空吗"))
    assert "没有引用的旧结论" not in captured[0]
