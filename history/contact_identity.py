"""Choose a local export by WeChat contact ID before considering a remark."""

from __future__ import annotations

import json
import re
from pathlib import Path

from context.name_mapper import FriendNameMapper
from history.local_files import check_path, validate_id


def export_mapper(storage: Path) -> FriendNameMapper:
    check_path(storage, directory=True)
    check_path(storage / "name_map.json")
    check_path(storage / "profiles", directory=True)
    return FriendNameMapper(str(storage / "name_map.json"), str(storage), strict=True)


def _read_dict(path: Path, *, optional=False) -> dict:
    if not check_path(path):
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(value, dict):
            return value
    except (UnicodeError, json.JSONDecodeError):
        pass
    if optional:
        return {}
    raise ValueError("本地好友或历史元数据格式错误")


def _owner(history: Path, meta: Path) -> tuple[str, str]:
    details = _read_dict(meta, optional=True)
    owner = details.get("wxid")
    if not owner and check_path(history):
        # Older exports may lack a metadata file. Only consult the first
        # non-empty row here. The selected history is checked again on save.
        try:
            with history.open(encoding="utf-8-sig") as stream:
                first = next((line for line in stream if line.strip()), "{}")
            row = json.loads(first)
            if isinstance(row, dict):
                owner = row.get("wxid")
        except (UnicodeError, json.JSONDecodeError):
            pass  # An unrelated damaged export must not block all contacts.
    label = details.get("display_name")
    return owner or "", label if isinstance(label, str) else ""


def _exports(storage: Path):
    history, metadata, trash = (storage / key for key in ("history", "history_meta", "history_trash"))
    for directory in (history, metadata, trash):
        check_path(directory, directory=True)
    ids = {path.stem for path in history.glob("*.jsonl")}
    ids.update(path.stem for path in metadata.glob("*.json"))
    for friend_id in ids:
        path = history / f"{friend_id}.jsonl"
        meta = metadata / f"{friend_id}.json"
        active = check_path(path)
        owner, name = _owner(path, meta)
        stamp = (meta if meta.exists() else path).stat().st_mtime_ns
        yield friend_id, owner, name, active, stamp
    # A recycled export reserves its ID, including when the name map is lost.
    for folder in trash.glob("*"):
        if not re.fullmatch("[0-9a-f]{32}", folder.name) or not check_path(folder, directory=True):
            continue
        entry = _read_dict(folder / ".trash.json", optional=True)
        if not entry:
            continue
        try:
            friend_id = validate_id(entry.get("friend_id"))
        except ValueError:
            continue
        path = folder / f"{friend_id}.jsonl"
        if check_path(path):
            owner, name = _owner(path, folder / f"{friend_id}.json")
            yield friend_id, owner, name, False, folder.stat().st_mtime_ns


def resolve_export(storage: Path, mapper: FriendNameMapper, name: str, wxid: str):
    """Return (friend_id, prior display name, prior binding, active duplicate count)."""
    if not name or not wxid:
        raise ValueError("联系人名称或微信内部 ID 为空，已停止保存")
    mapping = mapper.all_mappings()
    bound = mapping.get(name)
    friends = _read_dict(storage / "friends.json")
    metadata = {key: item["friend_id"] for key, item in friends.items()
                if isinstance(item, dict) and isinstance(item.get("friend_id"), str)}
    linked = {value for value in (bound, metadata.get(name)) if value}
    reserved = set(metadata.values())
    matched, other = {}, set()
    conflict = "该备注已关联其他本地好友，请使用唯一备注后重试，原文件已保留"
    for friend_id, owner, label, active, stamp in _exports(storage):
        reserved.add(friend_id)
        if owner == wxid:
            # A current export outranks every recycled copy. Among current
            # copies, prefer this remark's verified binding, then newest export.
            rank = (active, friend_id == bound, stamp, friend_id)
            if friend_id not in matched or rank > matched[friend_id][0]:
                matched[friend_id] = rank, label
        elif owner:
            other.add(friend_id)
            if active and label == name:
                raise ValueError(conflict)
    if linked & other or (matched and linked - matched.keys()):
        raise ValueError(conflict)
    if matched:
        friend_id = max(matched, key=lambda key: matched[key][0])
        if friend_id in other:
            raise ValueError("本地记录含有冲突的微信内部 ID，已停止保存")
        previous_name = matched[friend_id][1]
        if not previous_name:
            aliases = [key for key, value in mapping.items() if value == friend_id]
            previous_name = aliases[0] if len(aliases) == 1 else ""
        duplicates = max(0, sum(rank[0] for rank, _ in matched.values()) - 1)
    else:
        if len(linked) > 1:
            raise ValueError(conflict)
        friend_id = next(iter(linked)) if linked else mapper.available_id(name, reserved)
        previous_name, duplicates = "", 0
    return validate_id(friend_id), previous_name, bound, duplicates
