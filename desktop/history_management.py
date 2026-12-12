"""Recycle one local JSONL export and its metadata. No WeChat access."""

from __future__ import annotations

import json
import re
import uuid
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

from history.local_files import check_path, history_paths, validate_id
from history.storage import history_lock
from utils.atomic_io import write_json_atomic


def _trash_dir(storage: Path) -> Path:
    trash = storage / "history_trash"
    check_path(storage, directory=True)
    check_path(trash, directory=True)
    return trash


def _read_object(path: Path) -> dict:
    if not check_path(path):
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _entry(storage: Path, trash_id: str) -> tuple[Path, dict]:
    if not isinstance(trash_id, str) or not re.fullmatch("[0-9a-f]{32}", trash_id):
        raise ValueError("无效的回收站 ID")
    folder = _trash_dir(storage) / trash_id
    if not check_path(folder, directory=True) or not check_path(folder / ".trash.json"):
        raise FileNotFoundError("回收站中没有该记录")
    info = _read_object(folder / ".trash.json")
    friend_id = validate_id(info.get("friend_id"))
    if (not isinstance(info.get("deleted_at"), str)
            or not isinstance(info.get("has_meta"), bool)
            or not isinstance(info.get("display_name"), str)
            or (info.get("message_count") is not None and type(info["message_count"]) is not int)):
        raise ValueError("回收站记录格式错误")
    if (not check_path(folder / f"{friend_id}.jsonl")
            or check_path(folder / f"{friend_id}.json") != info["has_meta"]):
        raise FileNotFoundError("回收站记录不完整")
    return folder, {"trash_id": trash_id, "friend_id": friend_id,
                    "display_name": info["display_name"], "deleted_at": info["deleted_at"],
                    "message_count": info.get("message_count")}


def list_deleted_history(root: Path) -> list[dict]:
    storage = Path(root) / "storage"
    entries = []
    for folder in _trash_dir(storage).glob("*"):
        try:
            _, entry = _entry(storage, folder.name)
        except (ValueError, FileNotFoundError):
            continue  # Incomplete or unrelated folders are never restored automatically.
        entries.append(entry)
    return sorted(entries, key=lambda entry: entry["deleted_at"], reverse=True)


def _move_pair(history: Path, meta: Path, target: Path, target_meta: Path) -> None:
    """Move metadata first. The JSONL move commits the pair."""
    if check_path(target) or check_path(target_meta):
        raise FileExistsError("已有该好友的本地记录或元数据，恢复会覆盖现有文件，已停止")
    has_meta = check_path(meta)
    if has_meta:
        meta.rename(target_meta)
    try:
        history.rename(target)
    except OSError:
        if has_meta:
            target_meta.rename(meta)
        raise


def _clear_manifest(folder: Path) -> None:
    # Leave any unexpected files, including a partially rolled-back pair, intact.
    with suppress(OSError):
        if all(path.name == ".trash.json" for path in folder.iterdir()):
            (folder / ".trash.json").unlink(missing_ok=True)
            folder.rmdir()


def delete_history(root: Path, friend_id: str) -> dict:
    """Move exactly the selected export to storage/history_trash/<trash_id>/."""
    storage = Path(root) / "storage"
    history, meta = history_paths(storage, friend_id)
    with history_lock(history):
        if not check_path(history):
            raise FileNotFoundError("找不到该好友的本地聊天记录")
        details = _read_object(meta)
        name = details.get("display_name")
        if not isinstance(name, str) or not name.strip():
            names = _read_object(storage / "name_map.json")
            name = next((key for key, value in names.items() if value == friend_id), friend_id)
        count = details.get("message_count")
        manifest = {"friend_id": friend_id, "display_name": name,
                    "message_count": count if type(count) is int and count >= 0 else None,
                    "deleted_at": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
                    "has_meta": check_path(meta)}
        folder = _trash_dir(storage) / uuid.uuid4().hex
        folder.mkdir(parents=True)
        try:
            write_json_atomic(str(folder / ".trash.json"), manifest)
            _move_pair(history, meta, folder / history.name, folder / meta.name)
        except OSError:
            _clear_manifest(folder)
            raise
        return {"friend_id": friend_id, "trash_id": folder.name}


def restore_history(root: Path, trash_id: str) -> dict:
    storage = Path(root) / "storage"
    folder, info = _entry(storage, trash_id)
    friend_id = info["friend_id"]
    history, meta = history_paths(storage, friend_id)
    with history_lock(history):
        history.parent.mkdir(exist_ok=True)
        meta.parent.mkdir(exist_ok=True)
        _move_pair(folder / history.name, folder / meta.name, history, meta)
        _clear_manifest(folder)
        return {"friend_id": friend_id, "trash_id": trash_id}
