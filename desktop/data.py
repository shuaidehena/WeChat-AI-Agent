"""Small, dependency-free data layer for the desktop application."""
from __future__ import annotations

import json
import os
import heapq
import math
import re
from urllib.parse import urlsplit
from pathlib import Path
from datetime import date, datetime
from zoneinfo import ZoneInfo

from utils.atomic_io import write_json_atomic, write_text_atomic
from utils.friend_meta import resolve_friend_meta

ROOT = Path(__file__).resolve().parents[1]
PROVIDERS = ("deepseek", "qwen", "moonshot", "glm")
ENV_FIELDS = {f"LLM_{task}_{field}" for task in ("CHAT", "MEMORY", "PROFILE")
              for field in ("PROVIDER", "MODEL", "API_KEY", "BASE_URL", "TEMPERATURE", "MAX_TOKENS")}
ENV_FIELDS.update(("LLM_TIMEOUT", "LLM_PROFILE_TIMEOUT", "LLM_GATEWAY_TOKEN"))


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def read_env(path: Path) -> dict:
    values = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def save_models(path: Path, values: dict):
    """Only update supported keys; blank API keys retain existing secrets."""
    if set(values) - ENV_FIELDS:
        raise ValueError("存在不支持的模型设置")
    changes = {}
    for key, value in values.items():
        value = str(value).strip()
        if any(c in value for c in ("\n", "\r", "\x00", '"', "'")):
            raise ValueError("设置不能包含换行或引号")
        if key.endswith("PROVIDER") and value not in PROVIDERS:
            raise ValueError("请选择支持的模型服务商")
        if key.endswith("BASE_URL"):
            url = urlsplit(value)
            if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query or url.fragment:
                raise ValueError("模型地址必须是无凭据的 HTTP(S) URL")
        if key.endswith(("TEMPERATURE", "MAX_TOKENS", "TIMEOUT")):
            number = float(value)
            low, high = (0, 2) if key.endswith("TEMPERATURE") else ((1, 300) if key.endswith("TIMEOUT") else (1, 8192))
            if not math.isfinite(number) or not low <= number <= high or (not key.endswith("TEMPERATURE") and not number.is_integer()):
                raise ValueError("模型数值设置超出范围")
            if not key.endswith("TEMPERATURE"):
                value = str(int(number))
        if key.endswith("MODEL") and len(value) > 200:
            raise ValueError("模型名称无效")
        if key.endswith(("API_KEY", "TOKEN")) and not value:
            continue
        changes[key] = value
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    output, seen = [], set()
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in changes:
            if key not in seen:
                output.append(f"{key}={changes[key]}")
                seen.add(key)
        else:
            output.append(line)
    output.extend(f"{key}={value}" for key, value in changes.items() if key not in seen)
    write_text_atomic(str(path), "\n".join(output) + "\n")


def contacts(root: Path = ROOT) -> list[dict]:
    mapping = read_json(root / "storage/name_map.json", {})
    names = {str(v): str(k) for k, v in mapping.items()} if isinstance(mapping, dict) else {}
    result = []
    for path in sorted((root / "storage/history").glob("*.jsonl")):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        meta = read_json(root / "storage/history_meta" / f"{path.stem}.json", {}) or {}
        result.append({"id": path.stem, "name": meta.get("display_name") or names.get(path.stem, path.stem),
                       "history_version": f"{stat.st_mtime_ns}-{stat.st_size}",
                       "count": meta.get("message_count", "—"), "latest": meta.get("time_end") or "—",
                       "wxid": meta.get("wxid", ""), "path": str(path)})
    return result


def history_moment(value):
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        return moment.timestamp()
    except (ValueError, OverflowError, OSError):
        return float("-inf")


def history_page(path: Path, *, keyword="", sender="全部", start="", end="", page=0, size=100):
    for value in (start, end):
        if value:
            date.fromisoformat(value)
    if start and end and start > end:
        raise ValueError("开始日期不能晚于结束日期")
    selected, matched, invalid = [], 0, 0
    keep = (page + 1) * size
    with path.open(encoding="utf-8") as source:
        for position, line in enumerate(source):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError()
            except (ValueError, TypeError):
                invalid += 1
                continue
            text = str(row.get("text", row.get("content", "")))
            when = str(row.get("time", row.get("timestamp", "")))
            who = str(row.get("sender", ""))
            mine = who in ("me", "我")
            if keyword.casefold() not in text.casefold():
                continue
            if sender == "我" and not mine or sender == "对方" and mine:
                continue
            if start and when[:10] < start or end and when[:10] > end:
                continue
            order = history_moment(when)
            item = (order, position, (when, "我" if mine else "对方", text))
            if len(selected) < keep:
                heapq.heappush(selected, item)
            elif item > selected[0]:
                heapq.heapreplace(selected, item)
            matched += 1
    rows = [item[2] for item in sorted(selected, reverse=True)[page * size:keep]]
    return rows, matched, invalid


def save_preferences(values: dict, root: Path = ROOT):
    interval = float(values["interval"])
    if not 0.2 <= interval <= 3600:
        raise ValueError("轮询间隔须在 0.2 到 3600 秒之间")
    account = values.get("account_dir", "").strip()
    if account and not (Path(account) / "Msg/MicroMsg.db").is_file():
        raise ValueError("请选择含有 Msg/MicroMsg.db 的微信账号目录")
    write_json_atomic(str(root / "storage/desktop_settings.json"),
                      {"account_dir": account, "interval": interval})


def save_identity(values: dict, root: Path = ROOT):
    path = root / "storage/profile.json"
    profile = read_json(path, {}) or {}
    hobbies = values["hobbies"]
    if isinstance(hobbies, str):
        hobbies = hobbies.replace("，", ",").split(",")
    profile.update(name=values["name"].strip(), current_status=values["current_status"].strip(),
                   hobbies=[str(item).strip() for item in hobbies if str(item).strip()])
    write_json_atomic(str(path), profile)


def get_model_settings_summary(root=ROOT):
    # Do not instantiate LLMConfig here: dotenv mutates the server environment.
    from llm.config import PROVIDER_PRESETS
    local = read_env(Path(root) / ".env")
    environment = effective_environment()
    values = {**local, **environment}
    result = {}
    for task in ("chat", "memory", "profile"):
        prefix = f"LLM_{task.upper()}_"
        overrides = set()

        def selected(*keys, default=""):
            for key in keys:
                if values.get(key):
                    if key in environment:
                        overrides.add(key)
                    return values[key]
            return default
        def number(field, default):
            keys = [prefix + field, "LLM_" + field]
            if field == "TIMEOUT" and task != "profile":
                keys = ["LLM_TIMEOUT"]
            try:
                value = float(selected(*keys, default=default))
                return value if math.isfinite(value) else default
            except (ValueError, TypeError):
                return default

        provider = selected(prefix + "PROVIDER", "LLM_PROVIDER", default="deepseek").strip().lower()
        preset = PROVIDER_PRESETS.get(provider, PROVIDER_PRESETS["deepseek"])
        selected("LLM_GATEWAY_TOKEN")
        base = selected(prefix + "BASE_URL", "LLM_BASE_URL", provider.upper() + "_BASE_URL", default=preset["base_url"])
        parsed = urlsplit(base)
        # Old files may contain URL credentials/query tokens; omit them as well.
        base = f"{parsed.scheme}://{parsed.hostname or ''}" + (f":{parsed.port}" if parsed.port else "") + parsed.path
        key = selected(prefix + "API_KEY", preset["env_key"], "LLM_API_KEY", "DEEPSEEK_API_KEY")
        timeout = number("TIMEOUT", 30)
        if task == "profile" and not values.get("LLM_PROFILE_TIMEOUT"):
            timeout = min(timeout, 30)
        result[task] = {"provider": provider,
            "model": selected(prefix + "MODEL", provider.upper() + "_MODEL", default=preset["models"][task]),
            "base_url": base, "temperature": number("TEMPERATURE", .85 if task == "chat" else .3),
            "max_tokens": int(number("MAX_TOKENS", 512 if task == "chat" else 1024)),
            "timeout": timeout, "has_key": key.strip() not in ("", "your_api_key_here"),
            "env_override": bool(overrides)}
    return result


def effective_environment():
    """Exclude values injected by LLMConfig's dotenv loader, not OS overrides."""
    import sys
    module = sys.modules.get("llm.config")
    injected = getattr(module, "_dotenv_values", {})
    return {k: v for k, v in os.environ.items() if injected.get(k) != v}


def get_inbox(root=ROOT):
    items = read_json(Path(root) / "storage/reply_inbox.json", []) or []
    for item in items:
        if item.get("status") in (None, "generated"):
            item["status"] = "needs_context" if item.get("needs_context") else "pending"
    return items


def save_inbox(root, items):
    write_json_atomic(str(Path(root) / "storage/reply_inbox.json"), items)


def get_tasks_history(root=ROOT):
    path = Path(root) / "storage/tasks_history.json"
    return read_json(path, None) if path.exists() else (read_json(Path(root) / "storage/desktop_tasks.json", []) or [])


def save_tasks_history(root, items):
    write_json_atomic(str(Path(root) / "storage/tasks_history.json"), items[-200:])


def validate_friend_id(friend_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", friend_id or ""):
        raise ValueError("联系人 ID 无效")
    return friend_id


def get_friend_meta(root, friend_id, friend_name):
    validate_friend_id(friend_id)
    friends = read_json(Path(root) / "storage/friends.json", {}) or {}
    return resolve_friend_meta(friends, friend_id, friend_name)


def save_friend_meta(root, friend_name, friend_id, data):
    validate_friend_id(friend_id)
    if set(data) - {"relation", "tags", "notes"}:
        raise ValueError("不支持的联系人字段")
    data = dict(data)
    if isinstance(data.get("notes"), str):
        data["notes"] = data["notes"].splitlines()
    for key, value in data.items():
        if key == "relation" and not isinstance(value, str) or key in ("tags", "notes") and (not isinstance(value, list) or not all(isinstance(v, str) for v in value)):
            raise ValueError("联系人信息格式无效")
        if key == "relation":
            data[key] = value.strip()
        else:
            data[key] = [item.strip() for item in value if item.strip()]
    if len(data.get("relation", "")) > 200 or sum(map(len, data.get("tags", []))) > 1000 or sum(map(len, data.get("notes", []))) > 10000:
        raise ValueError("关系最多 200 字，标签合计最多 1000 字，补充信息合计最多 10000 字")
    path = Path(root) / "storage/friends.json"
    friends = read_json(path, {}) or {}
    name = next((name for name, value in friends.items() if isinstance(value, dict) and value.get("friend_id") == friend_id), friend_name)
    if friends.get(name, {}).get("friend_id") not in (None, "", friend_id):
        name = f"{friend_name} [{friend_id}]"
        if friends.get(name, {}).get("friend_id") not in (None, "", friend_id):
            raise ValueError("该名称已绑定其他联系人，请先核对微信内部 ID")
    friends[name] = {**friends.get(name, {}), **data, "friend_id": friend_id, "name": friend_name}
    write_json_atomic(str(path), friends)
    return friends[name]
