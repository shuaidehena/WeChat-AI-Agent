"""
历史消息存储
保存到 JSONL 格式（每行一条JSON）
"""

import sys
import os
import json
import threading
from datetime import datetime
from context.context_guard import ContextGuard

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


_file_locks = {}
_file_locks_guard = threading.RLock()


def history_lock(path):
    key = os.path.normcase(os.path.realpath(path))
    with _file_locks_guard:
        return _file_locks.setdefault(key, threading.RLock())


def history_tail_rows(path, limit=20):
    """Read only the last physical JSONL lines, preserving append order."""
    if limit <= 0:
        return []
    with history_lock(path):
        try:
            with open(path, "rb") as source:
                source.seek(0, os.SEEK_END)
                position = source.tell()
                chunks, newlines = [], 0
                while position > 0 and newlines < limit + 1:
                    size = min(65536, position)
                    position -= size
                    source.seek(position)
                    chunk = source.read(size)
                    chunks.append(chunk)
                    newlines += chunk.count(b"\n")
        except FileNotFoundError:
            return []
    rows = []
    for line in b"".join(reversed(chunks)).splitlines()[-limit:]:
        try:
            row = json.loads(line.decode("utf-8-sig"))
            if isinstance(row, dict):
                rows.append(row)
        except (UnicodeDecodeError, ValueError):
            continue
    return rows


class HistoryStorage:
    """历史消息存储器

    保存到 storage/history/{friend_id}.jsonl
    """

    def __init__(self, friend_id: str):
        if not ContextGuard.require_friend_id(friend_id, "历史存储"):
            raise ValueError("invalid friend_id")
        history_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "storage", "history"
        )
        os.makedirs(history_dir, exist_ok=True)
        self._path = os.path.join(history_dir, f"{friend_id}.jsonl")
        self._count: int = 0

    def save(self, messages: list[dict]):
        """追加保存消息"""
        with history_lock(self._path), open(self._path, "a", encoding="utf-8") as f:
            for msg in messages:
                record = {
                    "time": msg.get("time") or datetime.now().astimezone().isoformat(timespec="seconds"),
                    "sender": msg.get("sender", "friend"),
                    "text": msg.get("text", msg.get("content", "")),
                }
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
                self._count += 1

    def load(self) -> list[dict]:
        """加载全部消息"""
        if not os.path.exists(self._path):
            return []
        messages = []
        with history_lock(self._path), open(self._path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        messages.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
        return messages

    def get_recent(self, limit: int = 20, scan_tail: int = 800) -> list[dict]:
        """
        获取最近 N 条聊天记录（去重，供 Prompt 上下文使用）

        Args:
            limit: 返回条数上限
            scan_tail: 从文件尾部扫描的行数（大文件性能优化）

        Returns:
            [{"sender": "friend/me", "content": "..."}, ...]
        """
        if not os.path.exists(self._path):
            return []

        if limit <= 0 or scan_tail <= 0:
            return []
        raw = history_tail_rows(self._path, scan_tail)

        deduped: list[dict] = []
        for msg in raw:
            sender = msg.get("sender", "friend")
            text = str(msg.get("text", msg.get("content", ""))).strip()
            if not text:
                continue
            prev = deduped[-1] if deduped else None
            if (msg.get("source") != "wechatmsg_db" and prev
                    and prev["sender"] == sender and prev["content"] == text):
                continue
            deduped.append({"time": msg.get("time", msg.get("timestamp", "")), "sender": sender, "content": text})

        return deduped[-limit:]

    def count(self) -> int:
        return self._count
