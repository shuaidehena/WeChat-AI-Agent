"""Exercise the desktop workflow with synthetic controls and local SQLite fixtures."""
from pathlib import Path
import sqlite3
import threading
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from config.settings import valid_message_region
from context.title_name_validator import TitleNameValidator
from desktop import data
from desktop.web_server import Backend
from history import sqlite_archive as db
from listener.chat_tracker import ChatTracker
from listener.message_listener import MessageListener
from parser.message import Message
from tools import history_collector
from wechat import native_chat


def fixture_contact(connection):
    connection.execute("CREATE TABLE Contact(UserName, Remark, NickName, Alias)")
    connection.execute("CREATE TABLE Session(strUsrName, strNickName)")
    connection.executemany("INSERT INTO Contact VALUES(?,?,?,?)", [
        ("wxid_a", "（测试朋友）😊", "小张\u200b", "fixture_account"),
        ("wxid_b", "另一个人", "同名", None),
        ("wxid_c", "同名", "", None),
    ])
    connection.executemany("INSERT INTO Session VALUES(?,?)", [
        ("wxid_a", "（测试朋友）[微笑]"),
        ("wxid_session", "仅会话列表"),
    ])


def test_match_alias_normalization_and_confirm_candidates():
    conn = sqlite3.connect(":memory:")
    fixture_contact(conn)
    for query in ("小张", "wxid_a", "fixture_account", "（测试朋友）[微笑]"):
        assert db.resolve_contact(conn, name=query) == ("wxid_a", "（测试朋友）😊")
    assert db.resolve_contact(conn, name="仅会话列表")[0] == "wxid_session"
    for query, choices in [("测试朋友", ["wxid_a"]), ("同名", ["wxid_b", "wxid_c"]),
                           ("不存在的账号", [])]:
        with pytest.raises(db.ContactLookupError) as err:
            db.resolve_contact(conn, name=query)
        assert [x["wxid"] for x in err.value.candidates] == choices
    with pytest.raises(db.ContactLookupError):
        db.resolve_contact(conn, wxid="小张")
    assert db.resolve_contact(conn, wxid="wxid_c")[0] == "wxid_c"
    conn.close()


def test_extract_fixture_end_to_end_and_preserve_existing_on_empty(tmp_path, monkeypatch):
    account = tmp_path / "account"
    multi = account / "Msg/Multi"
    multi.mkdir(parents=True)
    contact = sqlite3.connect(account / "Msg/MicroMsg.db")
    fixture_contact(contact)
    contact.commit()
    contact.close()
    msg = sqlite3.connect(multi / "MSG0.db")
    msg.execute("CREATE TABLE MSG(localId, MsgSvrID, Type, SubType, IsSender, CreateTime, StrContent, DisplayContent, CompressContent, BytesExtra, StrTalker)")
    msg.executemany("INSERT INTO MSG VALUES(?,?,1,0,?,1700000000,?,'',NULL,NULL,?)", [
        (1, 21, 0, "其他人的消息", "wxid_c"), (2, 22, 0, "测试内容", "wxid_a"),
        (3, 23, 1, "我的回复", "wxid_a")])
    msg.commit()
    msg.close()
    monkeypatch.setattr(db, "STORAGE", tmp_path / "storage")
    monkeypatch.setattr(history_collector, "wechatmsg_db", db)
    for symbol in ("extract_messages", "save_history", "find_account_dir", "WeChatDBError"):
        monkeypatch.setattr(history_collector, symbol, getattr(db, symbol))
    before_import = {p: p.read_bytes() for p in account.rglob("*.db")}
    monkeypatch.setattr(history_collector, "FriendNameMapper", lambda: NS(resolve_or_create=lambda _: "test"))
    stages = []
    collector = history_collector.HistoryCollector(progress=lambda name, text: stages.append(name))
    monkeypatch.setattr(collector, "_read_current_chat_name", lambda: "（测试朋友）[微笑]")
    rows = collector.collect(account_dir=account)
    assert [(r["sender"], r["text"]) for r in rows] == [("friend", "测试内容"), ("me", "我的回复")]
    assert data.contacts(tmp_path)[0]["count"] == 2
    assert stages[0] == "read_title" and stages[-1] == "save_history"
    path = Path(collector.save_path())
    before = path.read_bytes()
    with pytest.raises(db.WeChatDBError, match="原文件已保留"):
        collector.collect(wxid="wxid_b", account_dir=account)
    assert path.read_bytes() == before
    assert {p: p.read_bytes() for p in account.rglob("*.db")} == before_import


def test_static_archive_refuses_unreadable_or_pending_input(tmp_path):
    source = tmp_path / "example.db"
    original = b"unreadable archive"
    source.write_bytes(original)
    with pytest.raises(db.WeChatDBError, match="SQLite"):
        with db._open_archive(source) as incoming:
            incoming.execute("SELECT name FROM sqlite_master").fetchall()
    sidecar = tmp_path / "example.db-wal"
    sidecar.write_bytes(b"unfinished transaction")
    with pytest.raises(db.WeChatDBError, match="未合并"):
        with db._open_archive(source):
            pytest.fail("incomplete archive should not be opened")
    assert source.read_bytes() == original
    assert sidecar.read_bytes() == b"unfinished transaction"


def box(x, y, w, h):
    return NS(left=x, top=y, right=x+w, bottom=y+h, width=lambda: w, height=lambda: h)


def test_native_messages_and_changed_header(monkeypatch, tmp_path):
    title = "（测试朋友）[微笑][微笑][微笑]"
    assert TitleNameValidator(str(tmp_path)).is_auto_reply_allowed(title)
    assert not valid_message_region(dict(left=17, top=3, right=994, bottom=996), 1050, 999)
    assert valid_message_region(dict(left=381, top=93, right=1050, bottom=782), 1050, 999)
    def row(text, x):
        return NS(name=text, rectangle=box(381, 100, 669, 75),
                  descendants=lambda **kw: [] if x is None else [NS(name="avatar", rectangle=box(x, 101, 51, 51))])
    pane = NS(name="消息", rectangle=box(381, 93, 669, 689),
              children=lambda **kw: [row("11:30", None), row("你好", 426), row("好的", 954)])
    heading = NS(name=title, rectangle=box(417, 27, 275, 36))
    root = NS(rectangle=box(0, 0, 1050, 999), descendants=lambda control_type:
              [pane] if control_type == "List" else [NS(name="搜索", rectangle=box(135, 20, 75, 30)), heading])
    monkeypatch.setattr(native_chat, "_root", lambda _: root)
    listener = MessageListener.__new__(MessageListener)
    listener.chat_partner = ""
    listener._wechat = NS(ensure_connected=lambda: True, activate=Mock(return_value=False))
    assert listener.refresh_chat_partner(False) == title
    assert [m.sender for m in listener.poll_messages(title)] == [title, "我"]
    monkeypatch.setattr(native_chat, "_header", Mock(side_effect=[title, "另一个人"]))
    assert listener.poll_messages(title) == []
    assert listener.read_error and not listener.chat_partner
    listener._wechat.activate.assert_not_called()


def test_native_unread_badge_ignores_preview(monkeypatch):
    def row(name, label, badge):
        avatar = NS(name=name, rectangle=box(99, 111, 60, 60))
        nodes = [NS(name="123", rectangle=box(174, 147, 120, 27))]
        if badge:
            nodes.append(NS(name="3", rectangle=box(151, 100, 25, 25)))
        return NS(name=name+label, rectangle=box(81, 93, 299, 96),
                  descendants=lambda control_type: [avatar] if control_type == "Button" else nodes)
    pane = NS(name="会话", rectangle=box(81, 93, 299, 906), children=lambda **kw: [
        row("张三", "你好", True), row("李四", "今天有5条未读", False), row("王五", "2条未读消息", False)])
    monkeypatch.setattr(native_chat, "_root", lambda _: NS(descendants=lambda **kw: [pane]))
    assert [(x["name"], x["unread_count"]) for x in native_chat.unread_sessions(None)] == [("张三", 3), ("王五", 2)]


def test_native_increment_does_not_apply_ocr_similarity(tmp_path):
    tracker = ChatTracker(str(tmp_path / "tracker.json"))
    frame = [Message("好友", "今天下午三点开会", 0, 0)]
    assert not tracker.diff("test", frame, exact_text=True)
    frame.append(Message("好友", "今天下午四点开会", 0, 50))
    assert tracker.diff("test", frame, exact_text=True) == [frame[-1]]
    assert not tracker.diff("test", frame, exact_text=True)


def test_task_failure_survives_reload_without_saving_candidate_ids(tmp_path):
    backend = Backend(tmp_path)
    backend.active["job"] = task = {"id": "test", "operation": "extract", "status": "running"}
    backend.tasks.append(task)
    backend.waiters["test"] = {"event": threading.Event()}
    def emit(**kw):
        backend.handle_event("job", "event", kw)
    emit(kind="stage", stage="find", text="账号定位")
    emit(kind="stage_done", stage="find", text="账号定位", seconds=.03)
    emit(kind="stage", stage="match", text="正在匹配联系人")
    assert task["stage_started_at"] and task["stage_text"] == "正在匹配联系人"
    emit(kind="error", text="重名", candidates=[{"wxid": "private_candidate"}])
    backend.handle_event("job", "exit", 1)
    history = data.get_tasks_history(tmp_path)
    assert history[0]["error"] == "重名" and history[0]["stages"][0]["seconds"] == .03
    assert backend.contact_choices["test"] and "private_candidate" not in str(history)
    backend.close()
