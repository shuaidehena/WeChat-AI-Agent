"""Scan every local JSONL export. Preserve repetitions, timestamps and original wording."""

import json
from pathlib import Path

from memory.content_filter import MEMORY_NOISE_PREFIXES
from memory.person_model import message_source_id


def chat_text(row: dict) -> str:
    """Keep short replies, emoji, English and times. Ignore placeholders, UI and bot output."""
    if row.get("source") == "wechatmsg_db" and row.get("type") not in (None, 1, "1"):
        return ""
    text = row.get("raw_text") or row.get("text") or row.get("content")
    if not isinstance(text, str) or not text.strip():
        return ""
    stripped = text.strip()
    if row.get("source") != "wechatmsg_db" and stripped in MEMORY_NOISE_PREFIXES:
        return ""
    if row.get("sender") in ("me", "我") and stripped.startswith(("[自动回复]:", "[自动回复]：")):
        return ""
    return text


def _duplicate(contact, row, servers, local_ids):
    """Some exports have no server ID until the message is acknowledged."""
    server = str(row.get("server_id") or "").strip()
    if server == "0":
        server = ""
    duplicate = False
    if server:
        duplicate = (contact, server) in servers
        servers.add((contact, server))
    if row.get("source_shard") and row.get("local_id") not in (None, ""):
        key = contact, str(row["source_shard"]), str(row["local_id"])
        if key in local_ids and (not server or not local_ids[key]):
            duplicate = True
        if server or key not in local_ids:
            local_ids[key] = server
    # Plain JSONL rows have no reliable identifier. Identical texts can be real repetitions.
    return duplicate


class HistoryReader:
    def __init__(self, history_dir: str = None):
        self.history_dir = Path(history_dir) if history_dir else Path(__file__).resolve().parents[1] / "storage/history"

    def collect(self) -> dict:
        my_messages, history = [], []
        sources, servers, local_ids = {}, set(), {}
        raw_count = files_read = malformed = 0

        for path in sorted(self.history_dir.glob("*.jsonl")):
            # Stream rows so that binary attachment fields never accumulate in memory.
            with path.open(encoding="utf-8-sig") as file:
                files_read += 1
                for number, line in enumerate(file, 1):
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        malformed += 1
                        continue
                    if not isinstance(row, dict):
                        malformed += 1
                        continue
                    sender = row.get("sender")
                    if sender not in ("me", "我", "friend", "对方"):
                        continue
                    text = chat_text(row)
                    if not text:
                        continue
                    own = sender in ("me", "我")
                    raw_count += int(own)
                    contact = str(row.get("wxid") or path.stem)
                    if _duplicate(contact, row, servers, local_ids):
                        continue
                    item = {
                        "sender": "me" if own else "friend",
                        "text": text,
                        "friend_id": contact,
                        "time": str(row.get("time") or row.get("timestamp") or ""),
                        "source_id": message_source_id(path.stem, row, number),
                        "source": row.get("source"),
                    }
                    history.append(item)
                    if own:
                        my_messages.append(item)
                        sources[contact] = sources.get(contact, 0) + 1

        return {
            "my_messages": my_messages,
            "all_history": history,
            "sources": sources,
            "raw_count": raw_count,
            "unique_count": len(my_messages),
            "files_read": files_read,
            "malformed": malformed,
        }
