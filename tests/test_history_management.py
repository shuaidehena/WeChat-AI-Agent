"""Synthetic local exports only. No real account, credentials or WeChat UI."""

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from context.name_mapper import FriendNameMapper
from desktop.data import contacts
from desktop.history_management import delete_history, list_deleted_history, restore_history
from history.source import archive as db
from tools import history_collector
from utils.atomic_io import write_json_atomic


def write(path, value):
    write_json_atomic(str(path), value)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def row(uid, text="模拟记录"):
    return {"source": "wechatmsg_db", "wxid": uid, "sender": "friend", "text": text}


def seed(root, friend_id="demo", uid="wxid_demo", name="旧备注"):
    storage = root / "storage"
    history = storage / "history" / f"{friend_id}.jsonl"
    meta = storage / "history_meta" / f"{friend_id}.json"
    history.parent.mkdir(parents=True, exist_ok=True)
    history.write_text(json.dumps(row(uid), ensure_ascii=False) + "\n", encoding="utf-8")
    write(meta, {"display_name": name, "wxid": uid, "message_count": 1})
    return history, meta


@pytest.fixture
def collect(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "STORAGE", tmp_path / "storage")
    monkeypatch.setattr(history_collector, "find_account_dir", lambda _: tmp_path)

    def run(name="新备注", uid="wxid_demo"):
        def fake_export(*args, **kwargs):
            return uid, name, [row(uid), row(uid, "新记录")], {
                "wxid": uid, "display_name": name, "message_count": 2}
        monkeypatch.setattr(history_collector, "extract_messages", fake_export)
        collector = history_collector.HistoryCollector()
        collector.collect(wxid=uid)
        return collector
    return run


def test_recycle_one_and_restore_exact_bytes(tmp_path):
    storage = tmp_path / "storage"
    history, meta = seed(tmp_path)
    other = seed(tmp_path, "other", "wxid_other", "其他")
    files = [storage / name for name in ("name_map.json", "friends.json", "profiles/demo.json",
                                         "vector_db/demo.json", "history/backup/demo-1.jsonl")]
    for path in files:
        write(path, {"旧备注": "demo", "其他": "other"})
    protected = {path: path.read_bytes() for path in [*files, *other]}
    original = {path: path.read_bytes() for path in (history, meta)}
    result = delete_history(tmp_path, "demo")
    assert not history.exists() and not meta.exists()
    assert [c["id"] for c in contacts(tmp_path)] == ["other"]
    entry, = list_deleted_history(tmp_path)
    assert entry == {**result, "display_name": "旧备注", "message_count": 1,
                     "deleted_at": entry["deleted_at"]}
    assert all(path.read_bytes() == raw for path, raw in protected.items())
    assert restore_history(tmp_path, entry["trash_id"]) == result
    assert list_deleted_history(tmp_path) == []
    assert all(path.read_bytes() == raw for path, raw in {**original, **protected}.items())
    with pytest.raises(FileNotFoundError):
        restore_history(tmp_path, result["trash_id"])


def test_recycle_without_meta_and_handle_conflicts(tmp_path):
    _, meta = seed(tmp_path)
    meta.unlink()
    write(tmp_path / "storage/name_map.json", {"备注": "demo"})
    first = delete_history(tmp_path, "demo")
    with pytest.raises(FileNotFoundError):
        delete_history(tmp_path, "demo")
    new, new_meta = seed(tmp_path, uid="wxid_new")
    with pytest.raises(FileExistsError):
        restore_history(tmp_path, first["trash_id"])
    assert read(new)["wxid"] == "wxid_new" and new_meta.exists()
    second = delete_history(tmp_path, "demo")
    newest, older = list_deleted_history(tmp_path)
    assert [newest["trash_id"], older["trash_id"]] == [second["trash_id"], first["trash_id"]]
    assert older["display_name"] == "备注" and older["message_count"] is None
    restore_history(tmp_path, first["trash_id"])
    assert not meta.exists() and read(new)["wxid"] == "wxid_demo"


@pytest.mark.parametrize("invalid", ["", "..", "../demo", r"..\demo", "demo.jsonl",
                                     "D:demo", "CON", "a" * 65, None, 0])
def test_invalid_paths_are_rejected(tmp_path, invalid):
    history, meta = seed(tmp_path)
    with pytest.raises(ValueError):
        delete_history(tmp_path, invalid)
    with pytest.raises(ValueError):
        restore_history(tmp_path, invalid)
    assert history.exists() and meta.exists()


@pytest.mark.parametrize("part", ["history", "history/demo.jsonl", "history_meta/demo.json",
                                  "history_trash"])
def test_reject_reparse_points_before_moving_anything(tmp_path, monkeypatch, part):
    history, meta = seed(tmp_path)
    (tmp_path / "storage/history_trash").mkdir()
    unsafe = tmp_path / "storage" / part
    lstat = Path.lstat

    def fake_reparse(path):
        info = lstat(path)
        if path == unsafe:
            return SimpleNamespace(st_mode=info.st_mode,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return info

    monkeypatch.setattr(Path, "lstat", fake_reparse)
    with pytest.raises(ValueError):
        delete_history(tmp_path, "demo")
    assert history.exists() and meta.exists()


@pytest.mark.parametrize("restoring", [False, True])
def test_second_move_failure_rolls_back(tmp_path, monkeypatch, restoring):
    history, meta = seed(tmp_path)
    if restoring:
        entry = delete_history(tmp_path, "demo")
    rename = Path.rename

    def fail_jsonl(path, target):
        if path.suffix == ".jsonl":
            raise PermissionError("模拟文件占用")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", fail_jsonl)
    with pytest.raises(PermissionError):
        if restoring:
            restore_history(tmp_path, entry["trash_id"])
        else:
            delete_history(tmp_path, "demo")
    assert history.exists() == meta.exists() == (not restoring)
    assert len(list_deleted_history(tmp_path)) == int(restoring)


def test_no_restore_over_orphan_meta_or_tampered_manifest(tmp_path):
    history, meta = seed(tmp_path)
    receipt = delete_history(tmp_path, "demo")
    write(meta, {"display_name": "新元数据"})
    with pytest.raises(FileExistsError):
        restore_history(tmp_path, receipt["trash_id"])
    manifest = tmp_path / "storage/history_trash" / receipt["trash_id"] / ".trash.json"
    write(manifest, {**read(manifest), "friend_id": "../other"})
    with pytest.raises(ValueError):
        restore_history(tmp_path, receipt["trash_id"])
    assert list_deleted_history(tmp_path) == []
    assert not history.exists() and read(meta)["display_name"] == "新元数据"


def test_rename_reuses_id_refreshes_live_mapper_and_preserves_profile(tmp_path, collect):
    storage = tmp_path / "storage"
    history, meta = seed(tmp_path)
    mapping = storage / "name_map.json"
    profile = storage / "profiles/demo.json"
    write(mapping, {"旧备注": "demo", "其他": "other"})
    write(profile, {"name": "旧备注", "friend_id": "demo", "facts": ["模拟资料"]})
    original = profile.read_bytes()
    live = FriendNameMapper(str(mapping), str(storage))
    assert live.get_id("旧备注") == "demo"
    assert collect().friend_id == "demo"
    assert collect("又改备注").friend_id == "demo"
    assert live.get_id("又改备注") == "demo" and live.get_id("旧备注") is None
    assert FriendNameMapper(str(mapping), str(storage)).all_mappings() == {
        "又改备注": "demo", "其他": "other"}
    assert [c["id"] for c in contacts(tmp_path)] == ["demo"]
    assert len(history.read_text(encoding="utf-8").splitlines()) == 2
    assert read(meta)["display_name"] == "又改备注"
    assert profile.read_bytes() == original


def test_legacy_missing_metadata_resolves_by_first_row(tmp_path, collect):
    history, meta = seed(tmp_path)
    meta.unlink()
    write(tmp_path / "storage/name_map.json", {"旧备注": "demo"})
    assert collect().save_path() == str(history)
    assert read(meta)["wxid"] == "wxid_demo"


def test_duplicate_uses_mapping_then_newest_and_keeps_other_copy(tmp_path, collect):
    older = seed(tmp_path, "older", name="先前")
    newer = seed(tmp_path, "newer", name="最近")
    mapping = tmp_path / "storage/name_map.json"
    write(mapping, {"先前": "older", "最近": "newer"})
    os.utime(older[1], (1234, 1234))
    before = [path.read_bytes() for path in older]
    result = collect()
    assert result.friend_id == "newer" and result.summary["duplicate_count"] == 1
    assert [path.read_bytes() for path in older] == before
    before = [path.read_bytes() for path in newer]
    assert collect("先前").friend_id == "older"
    assert [path.read_bytes() for path in newer] == before
    assert len(contacts(tmp_path)) == 2


@pytest.mark.parametrize("location", ["name_map", "friends", "meta", "history", "recycled"])
def test_conflicting_identity_is_never_overwritten(tmp_path, collect, location):
    storage = tmp_path / "storage"
    history, meta = seed(tmp_path)
    if location == "history":
        with history.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row("wxid_other")) + "\n")
    else:
        seed(tmp_path, "other", "wxid_other", "新备注" if location == "meta" else "其他")
        if location == "friends":
            write(storage / "friends.json", {"新备注": {"friend_id": "other"}})
        if location in ("name_map", "recycled"):
            write(storage / "name_map.json", {"新备注": "other"})
        if location == "recycled":
            delete_history(tmp_path, "other")
    before = {path: path.read_bytes() for path in storage.rglob("*") if path.is_file()}
    with pytest.raises(db.WeChatDBError):
        collect()
    assert {path: path.read_bytes() for path in storage.rglob("*") if path.is_file()} == before


def test_reextract_after_delete_keeps_id_but_does_not_restore_old_files(tmp_path, collect):
    seed(tmp_path)
    receipt = delete_history(tmp_path, "demo")
    assert collect().friend_id == "demo"
    with pytest.raises(FileExistsError):
        restore_history(tmp_path, receipt["trash_id"])
    assert len(list_deleted_history(tmp_path)) == 1


def test_live_append_is_preserved_in_backup_and_stable_reimport_is_idempotent(tmp_path, collect):
    history, _ = seed(tmp_path)
    with history.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"text": "模拟实时记录"}) + "\n")
    before = history.read_bytes()
    assert collect().friend_id == collect().friend_id == "demo"
    saved, = (history.parent / "backup").glob("demo-*.jsonl")
    assert saved.read_bytes() == before


def test_malformed_map_is_never_overwritten(tmp_path, collect, monkeypatch):
    seed(tmp_path)
    mapping = tmp_path / "storage/name_map.json"
    write(mapping, {"旧备注": "demo"})
    monkeypatch.setattr(history_collector, "save_history",
                        lambda *args: pytest.fail("unexpected save"))
    mapping.write_text("invalid", encoding="utf-8")
    with pytest.raises(db.WeChatDBError):
        collect()
    assert mapping.read_text(encoding="utf-8") == "invalid"


def test_failed_save_does_not_publish_name_change(tmp_path, collect, monkeypatch):
    seed(tmp_path)
    write(tmp_path / "storage/profiles/demo.json", {"name": "旧备注", "friend_id": "demo"})
    def fail(*args):
        raise PermissionError("模拟磁盘故障")
    monkeypatch.setattr(history_collector, "save_history", fail)
    with pytest.raises(PermissionError):
        collect()
    assert not (tmp_path / "storage/name_map.json").exists()


def test_unrelated_damaged_export_does_not_block_new_contact(tmp_path, collect):
    bad, meta = seed(tmp_path, "demo", "wxid_damaged")
    for path in (bad, meta):
        path.write_bytes(b"not json")
    result = collect("Demo", "wxid_new")
    assert result.friend_id == "demo2"
    assert bad.read_bytes() == meta.read_bytes() == b"not json"
    assert collect("Another", "wxid_new").friend_id == "demo2"
