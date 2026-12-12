"""Import a single local conversation. Current-window mode only identifies its title."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from context.name_mapper import FriendNameMapper
from history.source import archive as wechatmsg_db
from history.contact_identity import export_mapper, resolve_export
from history.source import (
    WeChatDBError,
    extract_messages,
    find_account_dir,
    save_history,
)


class HistoryCollector:
    """Read and verify a single contact before updating its local history."""

    def __init__(self, max_scrolls: int = 300, scroll_amount: int = 240,
                 ocr_reader=None, progress=None, name_mapper: FriendNameMapper | None = None):
        # Retained so existing batch callers do not break; no scrolling occurs.
        self.max_scrolls = max_scrolls
        self.scroll_amount = scroll_amount
        self._ocr = ocr_reader
        self.progress = progress
        self._name_mapper = name_mapper
        self._chat_partner = ""
        self._friend_id = ""
        self._jsonl_path = ""
        self._file_count = 0
        self._reached_top = False
        self.summary: dict = {}

    def collect(self, *, contact_name: str | None = None,
                wxid: str | None = None,
                account_dir: str | Path | None = None) -> list[dict]:
        if not contact_name and not wxid:
            if self.progress:
                self.progress("read_title", "识别当前微信聊天对象")
            contact_name = self._read_current_chat_name()
        if self.progress:
            self.progress("find_account", "查找本机微信数据目录")
        account = find_account_dir(account_dir)
        options = {"progress": self.progress} if self.progress else {}
        contact_wxid, actual_name, records, summary = extract_messages(
            account, name=contact_name, wxid=wxid, **options)
        if not records:
            raise WeChatDBError("已找到联系人，但本机消息库中没有该会话的记录。请核对账号和历史同步状态，原文件已保留")
        if contact_name and contact_name not in (actual_name, contact_wxid):
            # The exact contact lookup already succeeded; keep the user's
            # selected remark when the displayed name is the nickname.
            summary["requested_name"] = contact_name
        actual_name = actual_name.strip()
        if summary.get("wxid") != contact_wxid:
            raise WeChatDBError("联系人与导出记录的微信内部 ID 不一致，已停止保存")
        try:
            mapper = self._name_mapper or export_mapper(wechatmsg_db.STORAGE)
            friend_id, old_name, bound, duplicates = resolve_export(
                wechatmsg_db.STORAGE, mapper, actual_name, contact_wxid)
        except ValueError as exc:
            raise WeChatDBError(str(exc)) from exc
        if duplicates:
            summary["duplicate_count"] = duplicates
            message = f"已找到同一联系人的多份导出，本次更新 {friend_id}，其余 {duplicates} 份保留"
            if self.progress:
                self.progress("resolve_history", message)
            else:
                print(message)
        if self.progress:
            self.progress("save_history", f"保存并校验 {len(records)} 条聊天记录")
        path = save_history(friend_id, records, summary)
        try:
            mapper.bind_export(actual_name, friend_id, expected=bound, previous_name=old_name)
        except (OSError, ValueError) as exc:
            raise WeChatDBError("聊天记录已保存，但备注映射更新失败，请核对本地映射后重新提取") from exc
        self._chat_partner = actual_name
        self._friend_id = friend_id
        self._jsonl_path = str(path)
        self._file_count = len(records)
        self._reached_top = True
        self.summary = summary
        return records

    def _read_current_chat_name(self) -> str:
        from wechat.native_chat import read_title
        from wechat.ocr import OCRReader
        from context.title_name_validator import TitleNameValidator
        from wechat.screenshot import ScreenCapture
        from wechat.window import WeChatWindow

        wechat = WeChatWindow()
        if not wechat.find():
            raise WeChatDBError("请先打开微信，并切到要提取的聊天窗口")
        title = read_title(wechat)
        if title:
            return title
        for _ in range(3):
            if wechat.activate():
                break
            time.sleep(0.2)
        else:
            raise WeChatDBError("无法激活当前微信窗口")
        rect = wechat.get_rectangle()
        validator = TitleNameValidator()
        if self.progress:
            self.progress("ocr_title", "微信未提供标题控件，正在识别标题截图")
        from config.settings import TITLE_REGION
        title_region = ScreenCapture.get_absolute_region(rect, TITLE_REGION)
        capture = ScreenCapture()
        image = capture.capture(title_region)
        texts = (self._ocr or OCRReader()).recognize_image(image)
        candidates = [str(text).strip() for text in texts
                      if 2 <= len(str(text).strip()) <= 30]
        name = validator.pick_best(candidates)
        if not name:
            raise WeChatDBError("未识别到聊天标题，请打开具体对话，或改用备注、昵称或微信内部 ID 提取")
        return name

    def save_path(self) -> str:
        return self._jsonl_path

    def file_count(self) -> int:
        return self._file_count

    @property
    def chat_partner(self) -> str:
        return self._chat_partner

    @property
    def friend_id(self) -> str:
        return self._friend_id

    @property
    def reached_top(self) -> bool:
        """All currently available local database shards were processed."""
        return self._reached_top


def main() -> int:
    parser = argparse.ArgumentParser(
        description="从本机归档提取单个联系人的聊天记录")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--name", help="联系人精确备注名或昵称；不填则读取当前聊天标题")
    group.add_argument("--wxid", help="联系人的微信内部 ID，适合重名时使用")
    parser.add_argument("--account-dir", help="微信账号数据目录（多账号时必填）")
    parser.add_argument("--max-scrolls", type=int, default=300,
                        help=argparse.SUPPRESS)
    parser.add_argument("--scroll-amount", type=int, default=240,
                        help=argparse.SUPPRESS)
    args = parser.parse_args()
    collector = HistoryCollector(
        max_scrolls=args.max_scrolls, scroll_amount=args.scroll_amount)
    try:
        collector.collect(
            contact_name=args.name, wxid=args.wxid, account_dir=args.account_dir)
    except (WeChatDBError, OSError) as exc:
        print(f"❌ 提取失败: {exc}")
        return 1
    summary = collector.summary
    print(f"✅ {collector.chat_partner}: {collector.file_count()} 条")
    print(f"   时间: {summary['time_start']} → {summary['time_end']}")
    print(f"   文件: {collector.save_path()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
