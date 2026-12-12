"""Read a static, user-provided SQLite archive without changing its source files."""
from __future__ import annotations

import base64
from collections import Counter
from contextlib import contextmanager, closing
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import unicodedata
from zoneinfo import ZoneInfo

from history.local_files import check_path, history_paths
from history.storage import history_lock
from utils.atomic_io import write_json_atomic, write_text_atomic

ROOT = Path(__file__).resolve().parents[1]
STORAGE = ROOT / "storage"
LABELS = {
    3: "[图片]",
    34: "[语音]",
    43: "[视频]",
    47: "[动画表情]",
    48: "[位置]",
    49: "[分享或文件]",
}


class WeChatDBError(RuntimeError):
    """The local database cannot be read safely."""


class ContactLookupError(WeChatDBError):
    """Suggestions must be confirmed by ID, never guessed from a partial match."""

    def __init__(self, message, candidates):
        super().__init__(message)
        self.candidates = candidates


def _account_bases():
    return [ROOT / "archives"]


def find_account_dir(account_dir: str | Path | None = None) -> Path:
    if account_dir is None:
        account_dir = os.environ.get("WECHAT_DATA_DIR")
    if account_dir:
        candidate = Path(account_dir).expanduser().resolve()
        if not (candidate / "Msg" / "MicroMsg.db").is_file():
            raise WeChatDBError(f"本地归档目录无效: {candidate}")
        return candidate
    candidates = sorted({
        p.resolve() for base in _account_bases() for p in base.glob("*")
        if p.is_dir() and (p / "Msg" / "MicroMsg.db").is_file()
    })
    if len(candidates) != 1:
        raise WeChatDBError(
            f"找到 {len(candidates)} 个可用归档，请在设置中选择包含 Msg 的归档目录"
        )
    return candidates[0]


def _display_key(value):
    text = unicodedata.normalize("NFC", value or "")
    return re.sub(r"[\u200b\u200e\u200f\ufeff\ufe0e\ufe0f]", "", text).strip()


def _search_key(value):
    # Emoji may be rendered as [标签] in accessibility titles and as Unicode
    # in the database. Lossy conversions are for suggestions only.
    text = re.sub(r"\[[^\[\]]{1,16}\]", "", value)
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def resolve_contact(connection: sqlite3.Connection, *, name: str | None = None,
                    wxid: str | None = None) -> tuple[str, str]:
    if bool(name) == bool(wxid):
        raise WeChatDBError("必须提供联系人名称或微信 ID，且只能提供一个")
    query = (wxid or name).strip()
    target = _display_key(query)
    if not target:
        raise WeChatDBError("请输入有效的联系人名称或内部 ID")
    columns = {c[1].lower() for c in connection.execute("PRAGMA table_info(Contact)")}
    alias = "Alias" if "alias" in columns else "NULL"
    contacts = {}
    for uid, remark, nickname, handle in connection.execute(
            f"SELECT UserName, Remark, NickName, {alias} FROM Contact"):
        if uid:
            contacts[uid] = [remark, nickname, handle]
    # Some local conversations only have a session row. Keep separate names
    # for the same ID, and count distinct IDs when detecting ambiguity.
    session = {c[1].lower() for c in connection.execute("PRAGMA table_info(Session)")}
    if {"strusrname", "strnickname"} <= session:
        for uid, label in connection.execute("SELECT strUsrName, strNickName FROM Session"):
            if uid and label:
                contacts.setdefault(uid, []).append(label)
    choices, exact = [], []
    search = _search_key(target)
    for uid, values in contacts.items():
        labels = [s.strip() for s in values if isinstance(s, str) and s.strip()]
        display = labels[0] if labels else uid
        candidate = {"wxid": uid, "display_name": display}
        if uid == query or (not wxid and any(_display_key(s) == target for s in labels)):
            exact.append(candidate)
        elif not wxid and search:
            for label in labels:
                key = _search_key(label)
                if key and (search in key or (len(key) >= 2 and key in search)):
                    choices.append((abs(len(key) - len(search)), candidate))
                    break
    if len(exact) == 1:
        return exact[0]["wxid"], exact[0]["display_name"]
    candidates = exact or [item for _, item in sorted(choices, key=lambda pair: pair[0])]
    if candidates:
        message = (f"有 {len(exact)} 位同名联系人" if exact else "未完全匹配到联系人")
        raise ContactLookupError(message + "，请核对下方候选人的微信内部 ID 后选择，或修改名称重试", candidates[:10])
    raise ContactLookupError("未找到该联系人，请核对登录账号、备注、昵称或微信内部 ID，再重新提取", [])


def _decode_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _row_to_record(row: sqlite3.Row, wxid: str, shard: str) -> tuple[dict, bool]:
    compressed = row["CompressContent"]
    expanded = ""
    failed = False
    if compressed:
        try:
            import lz4.block
            expanded = lz4.block.decompress(
                compressed, uncompressed_size=min(len(compressed) << 10, 16 * 1024 * 1024)
            ).decode("utf-8", errors="replace").replace("\x00", "")
        except ImportError as exc:
            raise WeChatDBError("缺少 lz4，请安装 requirements.txt") from exc
        except Exception:
            failed = True
    raw = _decode_text(row["StrContent"])
    shown = _decode_text(row["DisplayContent"])
    content = expanded or raw or shown
    kind = int(row["Type"])
    if kind in (1, 10000):
        text = content
    else:
        text = LABELS.get(kind, f"[消息类型 {kind}]")
        if shown and not shown.lstrip().startswith("<"):
            text += " " + shown
    if kind == 10000:
        sender = "system"
    elif row["IsSender"]:
        sender = "me"
    elif wxid.endswith("@chatroom"):
        sender = "group"
    else:
        sender = "friend"
    timestamp = int(row["CreateTime"])
    record = {
        "time": datetime.fromtimestamp(
            timestamp, ZoneInfo("Asia/Shanghai")).isoformat(),
        "sender": sender,
        "text": text,
        "source": "wechatmsg_db",
        "wxid": wxid,
        "server_id": row["MsgSvrID"],
        "local_id": row["localId"],
        "type": kind,
        "subtype": int(row["SubType"]),
        "raw_content": content,
        "compressed_content_b64": (
            base64.b64encode(compressed).decode("ascii") if compressed else None),
        "bytes_extra_b64": (
            base64.b64encode(row["BytesExtra"]).decode("ascii")
            if row["BytesExtra"] else None),
        "source_shard": shard,
    }
    return record, failed


@contextmanager
def _open_archive(path: Path):
    # Only open finalized exports. Immutable SQLite readers ignore pending transactions.
    if any(sidecar.exists() and sidecar.stat().st_size
           for sidecar in (Path(str(path) + "-wal"), Path(str(path) + "-journal"))):
        raise WeChatDBError("归档还有未合并的写入记录，请选择完整的静态 SQLite 归档")
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA query_only=ON")
            yield conn
    except sqlite3.DatabaseError as exc:
        raise WeChatDBError("无法读取归档，请检查是否为完整且格式兼容的明文 SQLite 文件") from exc


def extract_messages(account_dir: Path, *, name: str | None = None,
                     wxid: str | None = None, progress=None) -> tuple[str, str, list[dict], dict]:
    """Load one exact contact from an existing, complete archive."""
    if progress:
        progress("resolve_contact", "在本地归档中精确匹配联系人")
    with _open_archive(account_dir / "Msg" / "MicroMsg.db") as connection:
        contact_wxid, display_name = resolve_contact(connection, name=name, wxid=wxid)
    shards = sorted(
        (p for p in (account_dir / "Msg" / "Multi").glob("MSG*.db") if p.stem[3:].isdigit()),
        key=lambda path: int(path.stem[3:]),
    )
    if not shards:
        raise WeChatDBError("未找到微信消息分片")
    records = []
    shard_stats = []
    decode_errors = 0
    for index, shard in enumerate(shards, 1):
        if progress:
            progress("shard", f"读取消息库 {index}/{len(shards)}：{shard.name}")
            progress("query", f"查询 {shard.name} 中该联系人的记录")
        with _open_archive(shard) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT localId, MsgSvrID, Type, SubType, IsSender, "
                "CreateTime, StrContent, DisplayContent, CompressContent, "
                "BytesExtra FROM MSG WHERE StrTalker=? "
                "ORDER BY CreateTime, localId", (contact_wxid,),
            ).fetchall()
        if progress:
            progress("parse", f"整理 {shard.name} 的 {len(rows)} 条记录")
        for row in rows:
            record, failed = _row_to_record(
                row, contact_wxid, shard.name)
            records.append(record)
            decode_errors += int(failed)
        shard_stats.append({
            "file": shard.name,
            "messages": len(rows),
            "merged_wal_frames": 0,
        })
    records.sort(key=lambda record: (
        record["time"], record["source_shard"], record["local_id"]))
    if len({
        (record["source_shard"], record["local_id"]) for record in records
    }) != len(records):
        raise WeChatDBError("消息 ID 重复，停止写入")
    summary = {
        "wxid": contact_wxid,
        "display_name": display_name,
        "message_count": len(records),
        "time_start": records[0]["time"] if records else None,
        "time_end": records[-1]["time"] if records else None,
        "type_counts": dict(Counter(
            str(record["type"]) for record in records)),
        "decompression_errors": decode_errors,
        "contact_wal_frames": 0,
        "shards": shard_stats,
    }
    return contact_wxid, display_name, records, summary


def save_history(friend_id: str, records: list[dict], summary: dict) -> Path:
    """Validate both local files before replacing this contact's export."""
    wxid = summary.get("wxid")
    if not wxid or not records or any(row.get("wxid", wxid) != wxid for row in records):
        raise WeChatDBError("导出为空或联系人不一致，已停止保存")
    try:
        path, meta = history_paths(STORAGE, friend_id)
        with history_lock(path):
            return _save_verified_history(path, meta, records, summary)
    except ValueError as exc:
        raise WeChatDBError("本地历史文件路径或格式有误，停止覆盖") from exc


def _save_verified_history(path: Path, meta: Path, records: list[dict], summary: dict) -> Path:
    wxid = summary["wxid"]
    conflict = "已有历史文件属于另一个微信联系人，停止覆盖"
    if meta.exists():
        details = json.loads(meta.read_text(encoding="utf-8-sig"))
        if not isinstance(details, dict) or details.get("wxid", wxid) != wxid:
            raise WeChatDBError(conflict)
    payload = "".join(
        json.dumps(record, ensure_ascii=False) + "\n" for record in records)
    if path.exists():
        # A live session can append local rows after an export. Preserve the
        # old file if the new snapshot would omit or change any prior row.
        offset, changed = 0, False
        with path.open(encoding="utf-8-sig") as source:
            for line in source:
                if not payload.startswith(line, offset):
                    changed = True
                    prior = json.loads(line) if line.strip() else {}
                    if (not isinstance(prior, dict) or prior.get("wxid", wxid) != wxid
                            or prior.get("source") == "wechatmsg_db" and not prior.get("wxid")):
                        raise WeChatDBError(conflict)
                offset += len(line)
        if changed:
            backup_dir = path.parent / "backup"
            check_path(backup_dir, directory=True)
            backup_dir.mkdir(exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            backup = backup_dir / f"{path.stem}-{timestamp}.jsonl"
            with path.open("rb") as source, backup.open("xb") as target:
                shutil.copyfileobj(source, target)
    write_text_atomic(str(path), payload)
    with path.open("r", encoding="utf-8") as saved:
        count = sum(1 for _ in saved)
    if count != len(records):
        raise WeChatDBError("写入后消息数量不符")
    write_json_atomic(str(meta), summary)
    return path
