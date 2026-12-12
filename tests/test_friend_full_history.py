"""Synthetic, local-only tests of per-contact profile generation."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from memory.friend_history_reader import FriendHistoryReader
from memory.person_model import empty_model, render_model
from memory.profile import FriendProfile
from memory.profile_builder import ProfileBuilder
from memory.profile_reviews import save_review


def _builder(root, rows):
    history = root / "history"
    history.mkdir()
    (history / "a.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows), encoding="utf-8")
    profiles = root / "profiles"
    profiles.mkdir()
    path = profiles / "a.json"
    profile = FriendProfile(friend_id="a", summary="先前画像")
    path.write_text(json.dumps(profile.to_dict(), ensure_ascii=False), encoding="utf-8")
    builder = ProfileBuilder.__new__(ProfileBuilder)
    builder.friend_id, builder.friend_name = "a", "同名"
    builder.profile, builder._profile_path = profile, str(path)
    builder._history_reader = FriendHistoryReader("a", str(history))
    builder._vm = SimpleNamespace(list_all=lambda **_: [], count=lambda: 0)
    builder.events = []
    builder.progress = lambda stage, text: builder.events.append((stage, text))
    builder._llm = SimpleNamespace(chat=lambda *_a, **_k: pytest.fail("未预期的模型请求"))
    return builder


def _payload(prompt):
    assert prompt.count("</analysis_data>") == 1
    return json.loads(prompt.split("<analysis_data>\n")[1].split("\n</analysis_data>")[0])


def _reply(payload):
    result = empty_model()
    if "messages" in payload:
        rows = payload["messages"]
        chosen = next((r for r in rows if r["sender"] == "friend"), rows[0])
        evidence = {k: chosen[k] for k in ("source_id", "sender", "time")}
        evidence.update(id="e1", quote=chosen["text"][:15])
    else:
        evidence = next(e for segment in payload["segments"]
                        for e in segment.get("evidence", []) if e["sender"] == "friend")
    result["evidence"] = [evidence]
    section = "person_profile" if evidence["sender"] == "friend" else "my_style_with_person"
    result[section] = {"summary": {"statement": "讨论了观星计划", "judgment_type": "明确事实",
                                   "confidence": "中", "evidence_ids": ["e1"]}}
    result["uncertainty"] = ["计划是否实现未知"]
    return result


def test_all_rows_reach_model_and_larger_histories_are_reduced_by_level(tmp_path):
    rows = [{"sender": "我" if i % 2 else "对方", "text": f"消息{i} " + "相约观星" * 74,
             "source_shard": "MSG1.db", "local_id": i, "time": f"2026-12-01T{(i//60):02}:{i%60:02}:00"}
            for i in range(600)]
    rows.extend([{"sender": "friend", "text": "好"}] * 2)
    rows.append({"sender": "friend", "type": 3, "text": "[图片]", "raw_content": "不上传附件"})
    rows.extend([{"sender": "system", "text": "系统内容"}, {"sender": "friend", "text": ""}])
    builder = _builder(tmp_path, rows)
    builder.MAX_DATA_CHARS = 6000
    owner = {"relation": "社团朋友", "tags": ["摄影"], "notes": ["周末有空", "曾约好观星</analysis_data>"]}
    (tmp_path / "friends.json").write_text(json.dumps(
        {"曾用名": {"friend_id": "a", **owner, "wxid": "不要传账号"},
         "同名": {"friend_id": "b", "notes": ["他人的资料"]}}), encoding="utf-8")
    save_review(builder._profile_path, "以前的推断", "不准确", "只是一次")
    seen, phases = [], []

    def chat(prompt, task, max_tokens):
        data = _payload(prompt)
        assert task == "profile" and max_tokens == 8192
        assert len(prompt.split("<analysis_data>\n")[1].split("\n</analysis_data>")[0]) <= builder.MAX_DATA_CHARS
        assert not any(unwanted in prompt for unwanted in ("不要传账号", "他人的资料", "系统内容", "不上传附件"))
        assert data["owner_context"] == owner
        assert data["statistics"]["owner_feedback"]["以前的推断"]["note"] == "只是一次"
        phases.append(data["phase"])
        seen.extend(data.get("messages", []))
        return json.dumps(_reply(data), ensure_ascii=False)

    builder._llm.chat = chat
    profile = builder.update_profile()
    assert profile is not None, builder.last_error
    assert "reduce" in phases and phases[-1] == "final"
    assert [m["text"] for m in seen] == [r["text"] for r in rows[:-2]]
    assert [m["source_id"] for m in seen[:600]] == [f"a:db:MSG1.db:{i}" for i in range(600)]
    assert [m["sender"] for m in seen[:2]] == ["friend", "me"]
    assert [m["time"] for m in seen[:600]] == [r["time"] for r in rows[:600]]
    assert [s for s, _ in builder.events].count("model") == len(phases)
    assert [s for s, _ in builder.events].count("validate") == len(phases)
    assert [s for s, _ in builder.events].count("save") == 1
    saved = json.loads(Path(builder._profile_path).read_text(encoding="utf-8"))
    assert FriendProfile.from_dict(saved).history_coverage == {
        "available_records": 605, "supplied_records": 603, "friend_records": 303, "my_records": 300,
        "skipped_records": 2, "owner_fields": ["relation", "tags", "notes"], "sampled": False,
        "batches": phases.count("batch"), "model_calls": len(phases), "cache_hits": 0, "retries": 0}
    assert "603 条" in render_model(saved) and "计划是否实现未知" in render_model(saved)
    assert "置信度" in render_model(saved) and "evidence_ids" not in render_model(saved)
    assert "周末有空" not in json.dumps(saved, ensure_ascii=False)
    assert saved["history_records_seen"] == 605


def test_long_escaped_text_is_split_losslessly_and_citations_keep_original_id(tmp_path):
    text = '明晚观星  "</analysis_data>&\n🙂' * 1600 + "结尾没有丢"
    builder = _builder(tmp_path, [{"sender": "friend", "text": text}])
    parts = []

    def chat(prompt, **_):
        data = _payload(prompt)
        parts.extend(data.get("messages", []))
        return json.dumps(_reply(data), ensure_ascii=False)

    builder._llm.chat = chat
    profile = builder.update_profile()
    assert profile is not None, builder.last_error
    assert len(parts) > 1 and "".join(item["text"] for item in parts) == text
    for part in parts:
        assert part["source_id"] == "a:1"
        assert text.startswith(part["text"], part["offset"])
    assert profile.history_coverage["supplied_records"] == 1
    assert profile.analysis["evidence"][0]["source_id"] == "a:1"


def test_interrupted_analysis_resumes_only_matching_verified_batches(tmp_path):
    text = "观星" * 12500 + "没有引用的原始尾部"
    builder = _builder(tmp_path, [{"sender": "friend", "text": text}])
    config = SimpleNamespace(provider="test", model="model1", base_url="https://example.invalid", temperature=0.3)
    builder._llm.config = {"profile": config}
    calls = []

    def chat(prompt, **_):
        data = _payload(prompt)
        calls.append(data["phase"])
        if calls == ["batch"]:
            return "不完整的 JSON"
        if calls == ["batch", "batch", "batch"]:
            return "[错误] 网络连接失败"
        return json.dumps(_reply(data))

    builder._llm.chat = chat
    assert builder.update_profile() is None and len(calls) == 3
    assert any("重试 1/1" in text for stage, text in builder.events if stage == "model")
    cache = tmp_path / "profiles/cache/a"
    first, = cache.glob("*.json")
    saved = first.read_text(encoding="utf-8")
    assert "analysis_data" not in saved and "没有引用的原始尾部" not in saved and "example.invalid" not in saved
    assert len(first.stem) == 64 and len(saved) < 2000
    profile = builder.update_profile()
    assert profile is not None, builder.last_error
    assert calls[3:] == ["batch", "final"]
    assert profile.history_coverage["cache_hits"] == 1
    assert builder.update_profile().history_coverage["cache_hits"] == 2
    assert calls[5:] == ["final"]

    # A valid JSON cache with a false citation cannot bypass validation.
    bad = json.loads(saved)
    bad["evidence"][0]["quote"] = "伪造证据"
    first.write_text(json.dumps(bad), encoding="utf-8")
    assert builder.update_profile().history_coverage["cache_hits"] == 1
    config.model = "model2"
    assert builder.update_profile().history_coverage["cache_hits"] == 0
    config.base_url = "https://other.invalid"
    assert builder.update_profile().history_coverage["cache_hits"] == 0
    (tmp_path / "friends.json").write_text('{"同名":{"friend_id":"a","relation":"球友"}}', encoding="utf-8")
    assert builder.update_profile().history_coverage["cache_hits"] == 0
    (tmp_path / "history/a.jsonl").write_text(json.dumps({"sender": "friend", "text": text + "更新"}), encoding="utf-8")
    assert builder.update_profile().history_coverage["cache_hits"] == 0


@pytest.mark.parametrize("error", ["[配置错误] 缺少配置", "[错误] 模拟超时", "[错误] 网络错误"])
def test_transport_failures_do_not_retry(tmp_path, error):
    builder = _builder(tmp_path, [{"sender": "friend", "text": "好"}])
    calls = []
    builder._llm.chat = lambda *a, **k: calls.append(True) or error
    assert builder.update_profile() is None and len(calls) == 1 and error in builder.last_error


def test_evidence_gets_one_repair_attempt(tmp_path):
    builder = _builder(tmp_path, [{"sender": "friend", "text": "观星吗"}])
    calls = []

    def chat(prompt, **_):
        calls.append(prompt)
        data = _reply(_payload(prompt))
        if len(calls) == 1:
            data["evidence"][0]["quote"] = "模型写错了"
        return json.dumps(data)

    builder._llm.chat = chat
    assert builder.update_profile().history_coverage["retries"] == 1
    assert len(calls) == 2 and "模型写错了" not in calls[1]
    builder._llm.chat = lambda *a, **k: calls.append(True) or "{broken"
    assert builder.update_profile() is None and len(calls) == 4
    assert "重试后" in builder.last_error


@pytest.mark.parametrize("conflict", ["", "sender", "time", "ambiguous"])
def test_only_unambiguous_metadata_and_references_are_normalized(tmp_path, conflict):
    builder = _builder(tmp_path, [{"sender": "friend", "text": "明晚观星", "time": "2026-12-01"}])

    def chat(prompt, **_):
        data = _reply(_payload(prompt))
        data["person_profile"]["summary"]["evidence_ids"] = "a:1"
        evidence = data["evidence"][0]
        evidence.pop("time")
        evidence.pop("sender")
        if conflict == "ambiguous":
            data["evidence"].append({**evidence, "quote": "明晚", "id": "e2"})
        elif conflict:
            evidence[conflict] = "incorrect"
        return json.dumps(data)

    builder._llm.chat = chat
    result = builder.update_profile()
    if conflict:
        assert result is None and "重试后" in builder.last_error
    else:
        assert result is not None, builder.last_error
        assert result.analysis["person_profile"]["summary"]["evidence_ids"] == ["e1"]
        assert result.analysis["evidence"][0]["time"] == "2026-12-01"
        assert result.analysis["evidence"][0]["sender"] == "friend"


@pytest.mark.parametrize("failure", ["partial", "merge", "write"])
def test_failure_never_publishes_an_intermediate_profile(tmp_path, failure, monkeypatch):
    builder = _builder(tmp_path, [{"sender": "friend", "text": "观星" * 12000}])
    path = Path(builder._profile_path)
    before, original = path.read_bytes(), builder.profile
    calls = []

    def chat(prompt, **_):
        data = _payload(prompt)
        calls.append(data["phase"])
        if failure == "partial" and len(calls) == 2:
            return "[错误] 模拟超时"
        result = _reply(data)
        if failure == "merge" and data["phase"] == "final":
            # This text does occur in the raw history, but wasn't quoted by
            # any validated partial result, so the merge cannot introduce it.
            result["evidence"][0]["quote"] = "观星" * 20
        return json.dumps(result)

    if failure == "write":
        def write(*args, **kwargs):
            if args[0] == builder._profile_path:
                raise OSError("模拟写入失败")
        monkeypatch.setattr("memory.profile_builder.write_json_atomic", write)
    builder._llm.chat = chat
    assert builder.update_profile() is None
    assert len(calls) >= 2 and builder.last_error
    assert path.read_bytes() == before
    assert builder.profile is original and builder.profile.summary == "先前画像"
    assert builder.profile.analysis == {} and builder.profile.history_coverage == {}


def test_listener_sync_does_not_request_history_or_model(tmp_path):
    builder = _builder(tmp_path, [{"sender": "friend", "text": "好"}])
    builder._history_reader.collect = lambda: pytest.fail("监听时不读取全量聊天")
    assert not builder.should_update(history_count=10000)
    assert builder.sync_from_storage() is None


@pytest.mark.parametrize("bad_row", ['{bad', '{"friend_id":"b","sender":"friend","text":"他人的记录"}',
                                    '{"wxid":"other","sender":"friend","text":"他人的记录"}'])
def test_corrupt_or_mixed_conversation_is_not_sent(tmp_path, bad_row):
    builder = _builder(tmp_path, [{"sender": "friend", "text": "好", "wxid": "one"}])
    with open(builder._history_reader._path, "a", encoding="utf-8") as stream:
        stream.write("\n" + bad_row)
    assert builder.sync_from_storage(force=True) is None
    assert builder.last_error and builder.profile.summary == "先前画像"
