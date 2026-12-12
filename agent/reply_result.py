"""Separate sendable text from alternatives and questions for the owner."""
import json


def parse_reply(raw):
    text = raw.strip() if isinstance(raw, str) else ""
    decoder = json.JSONDecoder()
    value = None
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            candidate, _ = decoder.raw_decode(text[index:])
        except ValueError:
            continue
        if isinstance(candidate, dict):
            value = candidate
            break
    invalid = {"reply": "", "alternative": "", "needs_context": True,
               "clarification": "模型没有返回有效的回复结构，请重试或手动确认。"}
    if not isinstance(value, dict):
        return invalid
    value = dict(value)
    for key in ("alternative", "clarification"):
        if value.get(key) is None:
            value[key] = ""
    if (not isinstance(value.get("needs_context"), bool)
            or any(not isinstance(value.get(key), str) for key in ("reply", "alternative", "clarification"))):
        return invalid
    for key in ("reply", "alternative", "clarification"):
        value[key] = value[key].strip()
    if (not value["needs_context"] and value["reply"]
            and value["clarification"].casefold() in {"无", "无须确认", "无需确认", "none"}):
        value["clarification"] = ""
    if value["needs_context"] or value["clarification"] or not value["reply"]:
        return {**invalid, "clarification": value["clarification"] or "请补充当前消息所需的关键上下文。"}
    return {key: value[key] for key in invalid}
