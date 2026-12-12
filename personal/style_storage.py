"""
PersonalStyle 持久化
保存至 storage/personal/my_style.json
"""

import os
import sys
import json
import threading
from copy import deepcopy
from memory.style_context import file_signature
from datetime import datetime

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from personal.style_schema import PersonalStyle
from utils.atomic_io import write_json_atomic


_style_cache = {}
_style_lock = threading.RLock()


class StyleStorage:
    """个人风格存储"""

    DEFAULT_DIR = "storage/personal"
    DEFAULT_FILE = "my_style.json"

    def __init__(self, filepath: str = None):
        if filepath is None:
            base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            filepath = os.path.join(base, self.DEFAULT_DIR, self.DEFAULT_FILE)
        self.filepath = os.fspath(filepath)

    def load(self) -> PersonalStyle:
        key = os.path.realpath(self.filepath)
        with _style_lock:
            signature = file_signature(key)
            cached = _style_cache.get(key)
            if cached and cached[0] == signature:
                return deepcopy(cached[1])
            try:
                with open(key, "r", encoding="utf-8") as source:
                    style = PersonalStyle.from_dict(json.load(source))
            except (OSError, ValueError, TypeError, AttributeError):
                style = PersonalStyle()
            _style_cache[key] = (signature, style)
            return deepcopy(style)

    def save(self, style: PersonalStyle, *, stats_only=False, preserve_previous=False) -> bool:
        with _style_lock:
            try:
                os.makedirs(os.path.dirname(os.path.abspath(self.filepath)), exist_ok=True)
                payload = style.to_dict()
                if os.path.isfile(self.filepath):
                    with open(self.filepath, encoding="utf-8") as source:
                        prior = json.load(source)
                    backup = self.filepath + ".before-v2.json"
                    if style.model_version == 2 and prior.get("model_version", 1) < 2 and not os.path.exists(backup):
                        write_json_atomic(backup, prior)
                    if stats_only or (prior.get("model_version", 1) >= 2 and style.model_version < 2):
                        numeric_fields = ("avg_length", "sentence_style", "common_words", "emoji_usage",
                                          "punctuation_style", "particle_words", "message_count", "sources",
                                          "raw_count", "files_read", "data_source", "history_fingerprint",
                                          "distribution")
                        payload = {**prior, **{key: payload[key] for key in numeric_fields}}
                    if not preserve_previous:
                        write_json_atomic(self.filepath + ".previous.json", prior)
                payload["updated_time"] = datetime.now().strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
                write_json_atomic(self.filepath, payload)
                return True
            except IOError:
                return False

    def restore_previous(self):
        with _style_lock:
            path = self.filepath + ".previous.json"
            if not os.path.isfile(path):
                raise ValueError("还没有可恢复的上一版画像")
            with open(path, encoding="utf-8") as source:
                previous = json.load(source)
            with open(self.filepath, encoding="utf-8") as source:
                current = json.load(source)
            write_json_atomic(self.filepath, previous)
            write_json_atomic(path, current)

    def exists(self) -> bool:
        return os.path.exists(self.filepath)
