"""Read WeChat's accessible controls without taking foreground focus."""
import re

from parser.message import Message


def _root(window):
    from pywinauto.uia_element_info import UIAElementInfo
    handle = window._window
    if not handle or handle.isMinimized:
        return None
    return UIAElementInfo(handle._hWnd)


def _list(root, labels):
    matches = [el for el in root.descendants(control_type="List")
               if el.name in labels and el.rectangle.width() > 0]
    return matches[0] if len(matches) == 1 else None


def _header(root, pane):
    # The title sits above the message list, not above the session list.
    area = pane.rectangle
    top = root.rectangle.top
    names = []
    for el in root.descendants(control_type="Text"):
        box = el.rectangle
        if (area.left <= box.left < area.left + area.width() * .55
                and top <= box.top < area.top and box.bottom <= area.top
                and box.width() > 0 and el.name.strip()):
            names.append((box.top, box.left, el.name.strip()))
    return min(names)[2] if names else ""


def read_title(window):
    try:
        root = _root(window)
        pane = _list(root, ("消息", "Messages")) if root else None
        return _header(root, pane) if pane else ""
    except Exception:
        # Window recreation, older controls, or inaccessible UIA provider.
        return ""


def _message(row, area, title):
    box = row.rectangle
    if box.bottom <= area.top or box.top >= area.bottom or not row.name.strip():
        return None
    # Avatar buttons distinguish genuine bubbles from centered system/time rows.
    sides = set()
    for button in row.descendants(control_type="Button"):
        b = button.rectangle
        if not button.name or b.width() < 16 or abs(b.width() - b.height()) > 4:
            continue
        if 0 <= b.left - area.left <= b.width() * 1.25:
            sides.add("left")
        if 0 <= area.right - b.right <= b.width() * 1.25:
            sides.add("right")
    if len(sides) != 1:
        return None
    return Message(sender=title if "left" in sides else "我", content=row.name.strip(),
                   x=box.left - area.left, y=box.top - area.top,
                   width=box.width(), height=box.height(), confidence=1.0)


def read_messages(window, expected):
    """None means unsupported. Never retry a changed identity as a locked OCR frame."""
    try:
        root = _root(window)
        pane = _list(root, ("消息", "Messages")) if root else None
        if pane is None:
            return None
        title = _header(root, pane)
        if not title or (expected and title != expected):
            return "", []
        area = pane.rectangle
        messages = []
        for row in pane.children(control_type="ListItem"):
            message = _message(row, area, title)
            if message:
                messages.append(message)
        if _header(root, pane) != title:
            return "", []
        return title, messages
    except Exception:
        return None


def unread_sessions(window):
    """Return visible unread rows and the UIA item used to select them."""
    try:
        root = _root(window)
        pane = _list(root, ("会话", "Chats")) if root else None
        if pane is None:
            return None
        result = []
        for row in pane.children(control_type="ListItem"):
            box = row.rectangle
            if box.bottom <= pane.rectangle.top or box.top >= pane.rectangle.bottom:
                continue
            buttons = row.descendants(control_type="Button")
            name = next((b.name.strip() for b in buttons if b.name.strip()
                         and 0 <= b.rectangle.left - box.left < box.width() * .2), "")
            if not name:
                continue
            # Do not treat a number in the message preview as an unread badge.
            badge = next((el.name for el in row.descendants(control_type="Text")
                          if el.rectangle.left < box.left + box.width() * .30
                          and re.fullmatch(r"\d{1,3}\+?", el.name)), "")
            label = row.name.removeprefix(name).strip()
            match = re.match(r"^\[?(\d+)\+?\s*条未读(?:消息)?\]?", label)
            if badge or match:
                result.append({"name": name, "unread_count": int(badge.rstrip("+") or match[1]),
                               "item": row})
        return result
    except Exception:
        return None


def select_session(item):
    """Use the session control itself, never a desktop coordinate in another app."""
    from pywinauto.controls.uiawrapper import UIAWrapper
    UIAWrapper(item).iface_selection_item.Select()
