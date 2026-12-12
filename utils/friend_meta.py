"""Resolve a contact's owner-supplied notes across display name changes."""


def resolve_friend_meta(friends, friend_id, name):
    if friend_id:
        for entry in friends.values():
            if isinstance(entry, dict) and entry.get("friend_id") == friend_id:
                return entry
    # Legacy files can have a name but no stable ID. Never borrow another ID's notes.
    entry = friends.get(name)
    if isinstance(entry, dict) and (not friend_id or not entry.get("friend_id")):
        return entry
    return {}
