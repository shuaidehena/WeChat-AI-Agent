"""Persistent contact policy contract shared by the runner and settings UI.

Explicit contact modes override defaults. Blacklists always ignore; quiet hours
downgrade automatic sends to drafts. A group without an override uses the group
default, including when global auto-send is enabled.
"""

from copy import deepcopy
from datetime import datetime
import json
import math
import os
import re
import threading

from utils.atomic_io import write_json_atomic


RE_GROUP_SUFFIX = re.compile(r"[（(](\d+)[)）]$")
DEFAULT_POLICY = {
    "default_mode": "inherit",
    "group_default_mode": "draft",
    "outgoing_prefix": "[自动回复]:",
    "debounce_seconds": 0.8,
    "quiet_hours": {"enabled": False, "start": "23:00", "end": "07:00"},
    "blacklist": ["微信支付", "文件传输助手", "微信团队", "微信运动", "服务通知"],
    "contacts": {},
}
_locks = {}
_locks_guard = threading.Lock()


def is_group_chat(name: str) -> bool:
    name = (name or "").strip()
    match = RE_GROUP_SUFFIX.search(name)
    return "群" in name or bool(match and int(match.group(1)) >= 3)


class ContactPolicyStore:
    def __init__(self, storage_dir: str = "storage"):
        self.path = os.path.abspath(os.path.join(storage_dir, "contact_policies.json"))
        with _locks_guard:
            self._lock = _locks.setdefault(os.path.normcase(self.path), threading.RLock())
        self._stamp = None
        self._cache = None

    is_group_chat = staticmethod(is_group_chat)

    @staticmethod
    def _number(value, field):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{field} must be a finite non-negative number")
        return float(value)

    @classmethod
    def _validate(cls, data: dict) -> dict:
        if not isinstance(data, dict):
            raise ValueError("policy must be an object")
        result = deepcopy(DEFAULT_POLICY)
        result.update(deepcopy(data))
        modes = {"inherit", "auto", "draft", "ignore"}
        if not isinstance(result["default_mode"], str) or result["default_mode"] not in modes:
            raise ValueError("invalid default_mode")
        if not isinstance(result["group_default_mode"], str) or result["group_default_mode"] not in modes - {"inherit"}:
            raise ValueError("invalid group_default_mode")
        if not isinstance(result["outgoing_prefix"], str):
            raise ValueError("outgoing_prefix must be text")
        result["debounce_seconds"] = cls._number(result["debounce_seconds"], "debounce_seconds")
        quiet = result["quiet_hours"]
        if not isinstance(quiet, dict):
            raise ValueError("quiet_hours must be an object")
        quiet = dict(DEFAULT_POLICY["quiet_hours"], **quiet)
        if not isinstance(quiet["enabled"], bool):
            raise ValueError("quiet_hours.enabled must be boolean")
        for field in ("start", "end"):
            if not isinstance(quiet[field], str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", quiet[field]):
                raise ValueError(f"quiet_hours.{field} must be HH:MM")
        result["quiet_hours"] = quiet
        blacklist = result["blacklist"]
        if not isinstance(blacklist, list) or any(not isinstance(n, str) or not n.strip() for n in blacklist):
            raise ValueError("blacklist must contain non-empty names or IDs")
        result["blacklist"] = list(dict.fromkeys(n.strip() for n in blacklist))
        contacts = result["contacts"]
        if not isinstance(contacts, dict):
            raise ValueError("contacts must be an object")
        for friend_id, policy in contacts.items():
            if not isinstance(friend_id, str) or not friend_id.strip() or not isinstance(policy, dict):
                raise ValueError("invalid contact policy")
            policy = dict(mode="inherit", cooldown_seconds=0, notes="") | policy
            if not isinstance(policy["mode"], str) or policy["mode"] not in modes:
                raise ValueError("invalid contact mode")
            policy["cooldown_seconds"] = cls._number(policy["cooldown_seconds"], "cooldown_seconds")
            if not isinstance(policy["notes"], str):
                raise ValueError("notes must be text")
            contacts[friend_id] = policy
        return result

    def _file_stamp(self):
        try:
            stat = os.stat(self.path)
            return stat.st_mtime_ns, stat.st_size, stat.st_ino
        except FileNotFoundError:
            return None

    def load(self) -> dict:
        with self._lock:
            stamp = self._file_stamp()
            if self._cache is None or stamp != self._stamp:
                if stamp is None:
                    data = deepcopy(DEFAULT_POLICY)
                else:
                    with open(self.path, encoding="utf-8") as stream:
                        data = self._validate(json.load(stream))
                self._cache, self._stamp = data, stamp
            return deepcopy(self._cache)

    def save(self, data: dict) -> dict:
        validated = self._validate(data)
        with self._lock:
            write_json_atomic(self.path, validated)
            self._cache, self._stamp = validated, self._file_stamp()
            return deepcopy(validated)

    def is_quiet_hours(self, now=None) -> bool:
        quiet = self.load()["quiet_hours"]
        if not quiet["enabled"]:
            return False
        now = datetime.now() if now is None else now
        minute = now.hour * 60 + now.minute
        start, end = (int(quiet[k][:2]) * 60 + int(quiet[k][3:]) for k in ("start", "end"))
        if start == end:
            return False  # Empty interval, rather than silently disabling sends all day.
        return start <= minute < end if start < end else minute >= start or minute < end

    def get_contact_policy(self, friend_id: str, friend_name: str = "") -> dict:
        data = self.load()
        policy = data["contacts"].get(friend_id, {})
        return {
            "friend_id": friend_id,
            "mode": policy.get("mode", "inherit"),
            "cooldown_seconds": policy.get("cooldown_seconds", 0),
            "notes": policy.get("notes", ""),
            "is_group": is_group_chat(friend_name or friend_id),
            "is_blacklisted": friend_id in data["blacklist"] or friend_name.strip() in data["blacklist"],
        }

    def set_contact_policy(self, friend_id: str, mode: str, cooldown_seconds: float | None = None, notes: str | None = None) -> dict:
        with self._lock:
            data = self.load()
            policy = dict(data["contacts"].get(friend_id, {}), mode=mode)
            if cooldown_seconds is not None:
                policy["cooldown_seconds"] = cooldown_seconds
            if notes is not None:
                policy["notes"] = notes
            data["contacts"][friend_id] = policy
            self.save(data)
            return self.get_contact_policy(friend_id)

    def effective_action(self, friend_id: str, friend_name: str, global_auto_send: bool) -> str:
        with self._lock:
            data = self.load()
            policy = self.get_contact_policy(friend_id, friend_name)
            if policy["is_blacklisted"]:
                return "ignore"
            mode = policy["mode"]
            if mode == "inherit":
                mode = data["group_default_mode"] if policy["is_group"] else data["default_mode"]
            if mode == "inherit":
                mode = "auto" if global_auto_send else "draft"
            if mode == "auto" and self.is_quiet_hours():
                return "draft"
            return mode

    def get_outgoing_prefix(self) -> str:
        return self.load()["outgoing_prefix"]

    def get_debounce_seconds(self) -> float:
        return self.load()["debounce_seconds"]
