"""
从单个联系人的 JSONL 提取双方原话。只有兼容旧接口的统计列表会去重、过滤。
"""

import sys
import os
import re
import json

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from memory.content_filter import clean_for_memory, is_memory_noise
from memory.person_model import message_source_id

DATE_RE = re.compile(r"^\d{4}年\d{1,2}月\d{1,2}日")
TIME_RE = re.compile(r"^(昨天|今天|星期)?\s*\d{1,2}:\d{2}")
PURE_NUM_RE = re.compile(r"^[\d\(\)\[\]\s\.,]+$")


class FriendHistoryReader:
    """读取单个好友的 storage 聊天历史"""

    NOISE_EXACT = {
        "哈哈", "呵呵", "嗯", "嗯嗯", "哦", "好的", "好", "ok", "OK",
        "收到", "👍", "在吗", "？", "?", "。", "…", "...",
    }
    MIN_LEN = 2

    def __init__(self, friend_id: str, history_dir: str = None):
        self.friend_id = friend_id
        if history_dir is None:
            base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            history_dir = os.path.join(base, "storage", "history")
        self._path = os.path.join(history_dir, f"{friend_id}.jsonl")

    def collect(self) -> dict:
        """
        Returns:
            {
              "friend_messages": [{"sender":"friend","text":"..."}, ...],
              "all_history": [...],           # 完整对话（去重后）
              "raw_friend_count": int,        # 去重前 friend 条数
              "unique_friend_count": int,
              "total_lines": int,
            }
        """
        if not os.path.exists(self._path):
            return self._empty()

        friend_msgs = []
        all_history = []
        seen_friend: set[str] = set()
        raw_friend = 0
        analysis_history = []
        prev = None
        total_lines = 0
        wxid = None

        for msg in self._read_lines():
            total_lines += 1
            if msg.get("friend_id") and msg["friend_id"] != self.friend_id:
                raise ValueError("聊天记录与所选联系人不符，请核对后重新提取")
            if msg.get("wxid"):
                if wxid and wxid != msg["wxid"]:
                    raise ValueError("聊天记录含多个微信联系人，请重新提取")
                wxid = msg["wxid"]
            # 微信数据库里的媒体仅有可见占位符。不要把附件、XML、账号等原始字段送给模型。
            raw_text = str(msg.get("text") or msg.get("content") or "")
            sender = {"我": "me", "对方": "friend"}.get(msg.get("sender"), msg.get("sender"))
            if raw_text.strip() and sender in ("me", "friend"):
                analysis_history.append({"text": raw_text, "sender": sender,
                    "time": str(msg.get("time") or msg.get("timestamp") or ""), "friend_id": self.friend_id,
                    "source_id": msg.get("_source_id"), "type": msg.get("type")})
            if (msg.get("source") == "wechatmsg_db"
                    and msg.get("type") != 1):
                continue
            text = clean_for_memory(raw_text)
            if not text:
                continue

            # 连续重复去重
            if prev and prev["sender"] == sender and prev["text"] == text:
                continue
            prev = {"sender": sender, "text": text}
            all_history.append({"sender": sender, "text": text})

            if sender not in ("friend",):
                continue

            if not self._is_valid_friend_message(text):
                continue

            raw_friend += 1
            norm = self._normalize(text)
            if norm in seen_friend:
                continue
            seen_friend.add(norm)
            friend_msgs.append({"sender": "friend", "text": text})

        return {
            "friend_messages": friend_msgs,
            "all_history": all_history,
            "analysis_history": analysis_history,
            "raw_friend_count": raw_friend,
            "unique_friend_count": len(friend_msgs),
            "total_lines": total_lines,
        }

    def _read_lines(self):
        # 流式读取，避免把数据库导出中的所有附件字段也保留在内存中。
        # 读取中断或 JSON 损坏时不能用残缺的记录覆盖先前的完整画像。
        with open(self._path, "r", encoding="utf-8-sig") as f:
            for number, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"聊天记录第 {number} 行损坏，请重新提取") from exc
                if not isinstance(row, dict):
                    raise ValueError(f"聊天记录第 {number} 行格式错误，请重新提取")
                row["_source_id"] = message_source_id(self.friend_id, row, number)
                yield row

    def _is_valid_friend_message(self, text: str) -> bool:
        if not text or len(text) < self.MIN_LEN:
            return False
        if text in self.NOISE_EXACT:
            return False
        if is_memory_noise(text):
            return False
        if DATE_RE.search(text):
            return False
        if TIME_RE.match(text):
            return False
        if PURE_NUM_RE.match(text):
            return False
        return True

    @staticmethod
    def _normalize(text: str) -> str:
        return re.sub(r"\s+", "", text.lower())

    @staticmethod
    def _empty() -> dict:
        return {
            "friend_messages": [],
            "all_history": [],
            "analysis_history": [],
            "raw_friend_count": 0,
            "unique_friend_count": 0,
            "total_lines": 0,
        }
