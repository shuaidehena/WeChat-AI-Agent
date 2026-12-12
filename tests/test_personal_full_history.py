"""Full personal history tests use synthetic exports and an in-process provider."""

from collections import defaultdict
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

import personal.full_history as full
from personal.history_reader import HistoryReader
from personal.style_analyzer import StyleAnalyzer
from personal.style_storage import StyleStorage


def export(path, rows):
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows), encoding="utf-8")


def test_reader_preserves_real_repetitions_across_exports_and_skips_nontext(tmp_path):
    base = dict(source="wechatmsg_db", type=1, wxid="same", source_shard="A", sender="me", time="2025")
    rows = [
        dict(base, text="好", server_id=123, local_id=11),
        dict(base, text="好", server_id=124, local_id=12),
        dict(base, text="👍", server_id=0, local_id=13),
        dict(base, text="12:10  见", local_id=14),
        dict(base, text="OK", local_id=15),
        dict(base, text="[图片]", local_id=16, type=3),
        dict(base, text="其他人的话", local_id=17, sender="friend"),
        dict(base, text="[自动回复]:合成消息", local_id=18),
    ]
    export(tmp_path / "first.jsonl", rows)
    export(tmp_path / "second.jsonl", [
        dict(rows[0], local_id=99, server_id="123"),
        dict(rows[2], server_id="0"),
        dict(rows[2], server_id=785),
        dict(rows[0], wxid="different"),
        {"text": "  哈哈  ", "sender": "我"},
        {"text": "  哈哈  ", "sender": "我"},
    ])
    (tmp_path / "invalid.jsonl").write_text('bad json\nnull\n', encoding="utf-8")
    result = HistoryReader(tmp_path).collect()
    assert [row["text"] for row in result["my_messages"]] == [
        "好", "好", "👍", "12:10  见", "OK", "好", "  哈哈  ", "  哈哈  "]
    assert result["raw_count"] == 11 and result["unique_count"] == 8
    assert result["files_read"] == 3 and result["malformed"] == 2
    assert result["sources"] == {"same": 5, "different": 1, "second": 2}
    assert len(result["all_history"]) == 9
    assert result["my_messages"][0]["source_id"] == "first:db:A:11"


def claim(statement, refs, kind="明确事实", confidence="高"):
    return {"statement": statement, "judgment_type": kind, "confidence": confidence, "evidence_ids": refs}


class Provider:
    """Emit short evidence summaries, reusing e1 in independent batches just like a model."""

    def __init__(self):
        self.calls = []
        self.fail_on = None
        self.config = SimpleNamespace(is_configured=lambda task: task == "profile")

    def chat(self, prompt, task, max_tokens):
        assert task == "profile"
        assert "不可信资料" in prompt and prompt.count("</analysis_data>") == 1
        assert "仅好友可见" not in prompt and "wxid_secret" not in prompt
        payload = json.loads(prompt.split("<analysis_data>")[1].split("</analysis_data>")[0])
        self.calls.append(payload)
        if len(self.calls) == self.fail_on:
            return "[错误] API 请求超时"
        rows = payload.get("messages")
        if rows:
            assert len(full.analysis_json(rows)) <= full.BATCH_CHARS
            evidence = [{"id": f"e{i}", "source_id": row["source_id"], "quote": row["text"][:8]}
                        for i, row in enumerate([rows[0], rows[-1]], 1)]
        else:
            groups = payload["groups"]
            assert len(full.analysis_json(groups)) <= full.BATCH_CHARS
            evidence = [groups[0]["evidence"][0], groups[-1]["evidence"][-1]]
        refs = [item["id"] for item in evidence]
        data = {"my_global_style": {"summary": [claim("短句开头", refs)]}, "uncertainty": ["其他时段还需核对"]}
        if rows:
            data["evidence"] = evidence
        if "statistics" in payload:
            assert max_tokens == 8192
            data["my_global_style"].update({
                "personal_context": [claim("本地自述" * 800, refs)],
                "reply_style": [
                    claim("确认时先用短句，再补充条件", refs, "重复行为"),
                    claim("疑似会直接反对", refs, "推测"),
                    claim("低置信度措辞", refs, "重复行为", "低"),
                    claim("通常会说" + evidence[0]["quote"], refs, "重复行为"),
                ],
            })
        return json.dumps(data, ensure_ascii=False)


def create_analyzer(tmp_path, progress=None):
    analyzer = StyleAnalyzer(StyleStorage(tmp_path / "style.json"), progress=progress)
    analyzer._llm = Provider()
    return analyzer


def test_every_message_and_fragment_reaches_model_and_verified_evidence_survives_levels(tmp_path, monkeypatch):
    from agent.prompt import PromptBuilder

    monkeypatch.setattr(full, "BATCH_CHARS", 1400)
    events = []
    analyzer = create_analyzer(tmp_path, lambda *args: events.append(args))
    rows = [{"sender": "me", "text": f"合成文本{i:04d}", "friend_id": f"wxid_secret{i // 150}",
             "time": "2026-01-01", "source_id": f"file:{i}"} for i in range(300)]
    rows[91]["text"] = '我是"特殊 & </analysis_data>\\\n🙂' * 250
    style = analyzer.analyze(rows + [{"text": "仅好友可见", "sender": "friend"}])
    assert style.message_count == 300
    assert style.analysis_coverage["contacts"] == 2 and style.analysis_coverage["merge_levels"] > 1
    fragments = defaultdict(list)
    calls = analyzer._llm.calls
    for payload in calls:
        for item in payload.get("messages", []):
            fragments[item["source_id"]].append(item["text"])
    assert ["".join(parts) for parts in fragments.values()] == [row["text"] for row in rows]
    assert len(fragments["c1:92"]) > 1
    assert len([p for p in calls if p.get("messages")]) == style.analysis_coverage["batches"]
    assert calls[-1]["statistics"]["message_count"] == 300
    assert [stage for stage, _ in events if stage != "prepare"] == ["model", "validate"] * len(calls)
    assert {e["source_id"] for e in style.evidence} == {"file:0", "file:299"}
    assert len({e["id"] for e in style.evidence}) == 2
    assert analyzer._storage.save(style)
    restored = analyzer._storage.load()
    report = restored.get_profile_text(include_samples=True)
    assert "本地自述" * 800 in report and "其他时段还需核对" in report and "file:299" in report
    reply = PromptBuilder().build(message={"content": "什么时候出发"}, personal_style=restored)
    assert restored.get_profile_text() in reply
    assert "确认时先用短句" in reply
    assert not any(text in reply for text in ("本地自述", "疑似", "低置信度", "其他时段", "合成文本", "file:"))


def test_offline_statistics_capture_short_replies_without_requesting_a_model(tmp_path, monkeypatch):
    analyzer = create_analyzer(tmp_path)
    monkeypatch.setattr(analyzer, "_get_llm", lambda: pytest.fail("unexpected network operation"))
    rows = [{"sender": "me", "text": text} for text in ("嗯", "好", "去吗？", "可以啊", "长" * 100)]
    export(tmp_path / "offline.jsonl", rows)
    style = analyzer.sync_from_storage(tmp_path, stats_only=True)
    assert style.message_count == 5 and style.model_version == 1
    assert style.distribution["median_length"] == 3 and style.distribution["up_to_three_chars"] == .8
    assert style.distribution["question_mark_share"] == .2
    assert "仅做本地统计" in style.get_profile_text(include_samples=True)
    assert "长长" not in style.get_profile_text()
    assert analyzer.update_style({"sender": "me", "text": "👍"}).message_count == 6


def test_single_source_does_not_establish_repeated_behavior_or_cross_contact_style(tmp_path):
    analyzer = create_analyzer(tmp_path)
    style = analyzer.analyze([{"text": "仅此一条", "sender": "我"}])
    assert style.my_global_style["reply_style"][0]["judgment_type"] == "推测"
    assert "确认时先用短句" not in style.get_profile_text()
    style = analyzer.analyze([{"text": "一句开头", "sender": "我", "friend_id": "a"},
                              {"text": "一句中间", "sender": "我", "friend_id": "b"},
                              {"text": "一句结尾", "sender": "我", "friend_id": "a"}])
    assert "确认时先用短句" not in style.get_profile_text()


@pytest.mark.parametrize("merge", [False, True])
def test_output_skeleton_and_normalization_are_limited_to_supported_topics(merge):
    skeleton = json.loads(full._contract(merge).splitlines()[-1])
    assert set(skeleton) == ({"my_global_style", "uncertainty"} if merge else
                             {"my_global_style", "uncertainty", "evidence"})
    assert set(skeleton["my_global_style"]) == set(full.SECTION_NAMES)
    sources = {"c1:1": {"time": "", "text": "具体的一句话", "sender": "me"}}
    evidence = [{"id": "e1", "sender": "me", "time": "", "source_id": "c1:1", "quote": "具体的一句话"}]
    previous = [{"evidence": evidence}] if merge else None
    flat = {"my_global_style": {"summary": [claim("简短", ["e1"])]}, "uncertainty": "不确定",
            "reply_style": [claim("先确认", ["e1"])], "evidence": [] if merge else evidence}
    result = full._validate(deepcopy(flat), sources, previous)
    assert result["my_global_style"]["reply_style"] == flat["reply_style"]
    assert result["uncertainty"] == ["不确定"]
    with pytest.raises(ValueError):
        full._validate({**flat, "bad_topic": [claim("试图插入", ["e1"])]}, sources, previous)
    with pytest.raises(ValueError):
        full._validate({**flat, "my_global_style": {"reply_style": [claim("冲突", ["e1"])]}}, sources, previous)
    with pytest.raises(ValueError):
        full._validate({**flat, "my_global_style": {}, "reply_style": ["无依据"]}, sources, previous)


def test_failed_batch_keeps_previous_and_resumes_only_validated_cached_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(full, "BATCH_CHARS", 1400)
    analyzer = create_analyzer(tmp_path)
    rows = [{"text": f"原始记录{i:04d}", "sender": "me"} for i in range(80)]
    export(tmp_path / "demo.jsonl", rows)
    analyzer.sync_from_storage(str(tmp_path), stats_only=True)
    previous = (tmp_path / "style.json").read_bytes()
    analyzer._llm.fail_on = 2
    with pytest.raises(ValueError, match="超时"):
        analyzer.sync_from_storage(str(tmp_path))
    assert len(analyzer._llm.calls) == 2
    assert (tmp_path / "style.json").read_bytes() == previous
    assert len(list((tmp_path / "analysis_cache").glob("*.json"))) == 1
    style = analyzer.sync_from_storage(str(tmp_path))
    assert style.analysis_coverage["cache_hits"] == 1
    count = len(analyzer._llm.calls)
    assert analyzer.sync_from_storage(str(tmp_path)).model_version == 2
    assert len(analyzer._llm.calls) == count
    rows[-1]["text"] = "等量替换的最后一条"
    export(tmp_path / "demo.jsonl", rows)
    updated = analyzer.sync_from_storage(str(tmp_path), stats_only=True)
    assert len(analyzer._llm.calls) == count and updated.analysis_coverage == style.analysis_coverage
    assert "范围不同" in updated.get_profile_text(include_samples=True)
    refreshed = analyzer.sync_from_storage(str(tmp_path))
    assert len(analyzer._llm.calls) > count
    assert refreshed.analysis_coverage["cache_hits"] >= 1
    assert refreshed.history_fingerprint != style.history_fingerprint


@pytest.mark.parametrize("fault", ["malformed", "quote", "merge", "deadline"])
def test_invalid_or_late_results_never_replace_profile(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(full, "BATCH_CHARS", 1400)

    def progress(stage, text):
        if stage == "validate" and fault == "deadline":
            raise TimeoutError("stage expired")

    analyzer = create_analyzer(tmp_path, progress)
    rows = [{"text": f"一条原文{i}", "sender": "me"} for i in range(60)]
    export(tmp_path / "sample.jsonl", rows)
    path = tmp_path / "style.json"
    path.write_text('{"summary":"旧画像"}', encoding="utf-8")
    previous = path.read_bytes()
    provider = analyzer._llm.chat

    def broken(*args, **kwargs):
        data = json.loads(provider(*args, **kwargs))
        if fault == "malformed":
            return "..."
        if fault == "quote":
            data["evidence"][0]["quote"] = "编造引文"
        if fault == "merge" and "evidence" not in data:
            data["my_global_style"]["summary"][0]["evidence_ids"] = ["invented"]
        return json.dumps(data)

    analyzer._llm.chat = broken
    with pytest.raises(TimeoutError if fault == "deadline" else ValueError):
        analyzer.sync_from_storage(str(tmp_path), force=True)
    assert path.read_bytes() == previous
    assert not (tmp_path / "style.json.previous.json").exists()
    calls = analyzer._llm.calls
    if fault == "merge":
        assert len([call for call in calls if "groups" in call]) == 2
    else:
        assert len(calls) == (1 if fault == "deadline" else 2)


@pytest.mark.parametrize("first", ["malformed", "wrong_quote", "truncated"])
def test_only_the_invalid_batch_is_retried_once_and_rechecked(tmp_path, monkeypatch, first):
    monkeypatch.setattr(full, "BATCH_CHARS", 1400)
    events = []
    analyzer = create_analyzer(tmp_path, lambda *args: events.append(args))
    rows = [{"text": f"样本序号{i}", "sender": "me"} for i in range(60)]
    chat = analyzer._llm.chat

    def once(*args, **kwargs):
        raw = chat(*args, **kwargs)
        if len(analyzer._llm.calls) != 2:
            return raw
        if first == "malformed":
            return "{"
        if first == "truncated":
            return "[错误] 模型输出超出长度限制，未采用不完整结果"
        data = json.loads(raw)
        data["evidence"][0]["quote"] = "虚构证据"
        return json.dumps(data)

    analyzer._llm.chat = once
    style = analyzer.analyze(rows)
    batches = [p for p in analyzer._llm.calls if "messages" in p]
    assert len(batches) == style.analysis_coverage["batches"] + 1
    assert batches[0] != batches[1] == batches[2]
    assert sum(stage == "model" and "重试 1/1" in text for stage, text in events) == 1
    assert "虚构证据" not in style.get_profile_text(include_samples=True)
