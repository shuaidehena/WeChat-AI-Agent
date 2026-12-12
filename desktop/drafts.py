"""Read-only draft generation, including historical replay, without a sender."""
import json
from pathlib import Path

from memory.person_model import MODEL_FIELDS, message_source_id
from memory.profile_reviews import claims_in, load_reviews, reviewed_model
from desktop.data import history_moment
from history.storage import history_tail_rows as _tail_rows


def history_rows(path):
    rows = []
    with Path(path).open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, 1):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append({"source_id": message_source_id(Path(path).stem, row, line_number),
                             "time": str(row.get("time") or row.get("timestamp") or ""),
                             "sender": {"我": "me", "对方": "friend"}.get(row.get("sender"), row.get("sender")), "text": str(row.get("text") or row.get("content") or "")})
    return sorted(rows, key=lambda row: history_moment(row["time"]))


def history_tail_rows(path, limit=20):
    return [{"time": str(row.get("time") or row.get("timestamp") or ""),
             "sender": {"我": "me", "对方": "friend"}.get(row.get("sender"), row.get("sender")),
             "text": str(row.get("text") or row.get("content") or "")}
            for row in _tail_rows(path, limit)]


def replay_inputs(root, friend, chosen):
    rows = history_rows(root / "storage/history" / (friend + ".jsonl"))
    matches = [i for i, row in enumerate(rows) if row["sender"] in ("friend", "对方")
               and (row["time"], row["text"]) == chosen]
    if len(matches) != 1:
        raise ValueError("请选择一条能唯一定位的对方消息")
    i = matches[0]
    cutoff = history_moment(rows[i]["time"])
    if cutoff == float("-inf"):
        raise ValueError("这条消息没有可核对的时间，请选择其他消息")
    earlier = [row for row in rows[:i] if float("-inf") < history_moment(row["time"]) < cutoff]
    reference = {row["source_id"]: row for row in earlier}
    models = {}
    for label, path in (("上一版", root / "storage/profiles/backup" / (friend + "-previous.json")),
                        ("当前版", root / "storage/profiles" / (friend + ".json"))):
        if not path.is_file():
            raise ValueError(label + "画像尚未保存，再成功更新一次好友画像后可对比")
        raw = json.loads(path.read_text(encoding="utf-8"))
        usable = {e["id"] for e in raw.get("evidence", [])
                  if e.get("source_id") in reference and e.get("quote")
                  and e["quote"] in reference[e["source_id"]]["text"]
                  and e.get("time") == reference[e["source_id"]]["time"]
                  and e.get("sender") == reference[e["source_id"]]["sender"]}
        # Only replay verifiable claims. Free text, current global style,
        # corrections, and later examples could reveal the historical answer.
        model = {}
        for key in MODEL_FIELDS:
            if key in ("uncertainty", "evidence"):
                continue
            model[key] = [{field: c[field] for field in ("statement", "judgment_type", "confidence", "evidence_ids")}
                          for c in claims_in(raw.get(key, {})) if set(c["evidence_ids"]) <= usable
                          and c.get("judgment_type") in ("明确事实", "重复行为", "推测")
                          and c.get("confidence") in ("高", "中", "低")]
        if not any(model.values()):
            raise ValueError(label + "画像缺少该消息之前可核对的证据，请选择更晚的消息或更新画像")
        models[label] = model
    actual = next((row["text"] for row in rows[i+1:] if row["sender"] in ("me", "我") and history_moment(row["time"]) > cutoff), "")
    return {"incoming": rows[i]["text"], "history": earlier[-20:], "models": models}, actual


def generate(request, root):
    from desktop.data import get_friend_meta
    from agent.prompt import PromptBuilder
    from agent.reply_result import parse_reply
    from personal.style_schema import PersonalStyle
    from personal.style_storage import StyleStorage
    from llm.client import LLMClient
    friend = request["friend_id"]
    if not friend or Path(friend).name != friend or friend in (".", ".."):
        raise ValueError("联系人无效")
    replay = request["operation"] == "replay_draft"
    friend_info = {} if replay else get_friend_meta(root, friend, request["friend_name"])
    if replay:
        inputs, actual = replay_inputs(root, friend, tuple(request["chosen"]))
        request = {**request, **inputs}
        models = inputs["models"]
        style = PersonalStyle()
    else:
        path = root / "storage/profiles" / (friend + ".json")
        raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        model = {key: raw[key] for key in MODEL_FIELDS if key in raw}
        models = {"草稿": reviewed_model(model, load_reviews(path)) if model else {"person_profile": raw}}
        style = StyleStorage(str(root / "storage/personal/my_style.json")).load()
    history = request.get("history", [])
    if request["operation"] == "try_draft":
        history = history_tail_rows(root / "storage/history" / (friend + ".jsonl"), limit=20)
    identity_path = root / "storage/profile.json"
    identity = json.loads(identity_path.read_text(encoding="utf-8")) if not replay and identity_path.is_file() else {}
    client = LLMClient()
    drafts = {}
    for label, model in models.items():
        prompt = PromptBuilder().build(message={"content":request["incoming"]}, history_context=history, profile=identity,
                                       personal_style=style, style_context={"profile_model":model}, friend_info=friend_info,
                                       friend_name=request["friend_name"], conversation_goal=request.get("goal", ""))
        raw = client.chat(prompt, task="chat")
        if raw.startswith(("[错误]", "[配置错误]")):
            raise ValueError(raw)
        drafts[label] = parse_reply(raw)
    if replay:
        drafts["actual"] = actual
    if request["operation"] == "try_draft":
        drafts["草稿"]["recent_history"] = history
    return drafts
