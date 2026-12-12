"""Path checks shared by local history import, recycling and restoration."""

import re
import stat
from pathlib import Path


def validate_id(friend_id: str) -> str:
    if (not isinstance(friend_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", friend_id)
            or re.fullmatch(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", friend_id, re.I)):
        raise ValueError("无效的好友 ID")
    return friend_id


def check_path(path: Path, *, directory=False) -> bool:
    """Do not follow symlinks, Windows junctions or other reparse points."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("历史记录路径不安全")
    return True


def history_paths(storage: Path, friend_id: str) -> tuple[Path, Path]:
    validate_id(friend_id)
    history = storage / "history" / f"{friend_id}.jsonl"
    meta = storage / "history_meta" / f"{friend_id}.json"
    check_path(storage, directory=True)
    for path in (history, meta):
        check_path(path.parent, directory=True)
        if check_path(path) and path.resolve().name != path.name:
            raise ValueError("好友 ID 大小写与已有文件不符")
    return history, meta
