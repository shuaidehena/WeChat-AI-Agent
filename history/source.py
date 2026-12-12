"""Stable exports for history consumers, with a read-only SQLite default."""
from importlib.util import find_spec

if find_spec("history.wechatmsg_db") is None:
    from . import sqlite_archive as archive
else:
    # Preserve the existing installation's local adapter if present.
    from . import wechatmsg_db as archive

WeChatDBError = archive.WeChatDBError
ContactLookupError = archive.ContactLookupError
extract_messages = archive.extract_messages
find_account_dir = archive.find_account_dir
save_history = archive.save_history
