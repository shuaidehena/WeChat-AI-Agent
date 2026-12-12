"""App-local editing shortcuts independent of keyboard-layout keysyms."""
import tkinter as tk
import os
import time


def read_clipboard(widget):
    if os.name != "nt":
        return widget.clipboard_get()
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    user.GetClipboardData.argtypes = (wintypes.UINT,)
    user.GetClipboardData.restype = wintypes.HANDLE
    kernel.GlobalLock.argtypes = (wintypes.HGLOBAL,)
    kernel.GlobalLock.restype = ctypes.c_void_p
    kernel.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
    widget.update_idletasks()
    for _ in range(20):
        if user.OpenClipboard(None):
            break
        time.sleep(0.01)
    else:
        raise tk.TclError("暂时无法访问剪贴板，请稍后重试；若持续失败，请从文件夹双击启动界面")
    try:
        handle = user.GetClipboardData(13)  # CF_UNICODETEXT
        if not handle:
            return ""
        address = kernel.GlobalLock(handle)
        if not address:
            raise tk.TclError("无法读取剪贴板")
        try:
            return ctypes.wstring_at(address)
        finally:
            kernel.GlobalUnlock(handle)
    finally:
        user.CloseClipboard()


def is_entry(widget):
    return widget.winfo_class() in ("Entry", "TEntry", "TCombobox")


def editable(widget):
    return str(widget.cget("state")) not in ("readonly", "disabled")


def insert_text(widget, text):
    if not editable(widget):
        return
    if is_entry(widget):
        if widget.selection_present():
            widget.delete("sel.first", "sel.last")
        widget.insert("insert", text)
    elif isinstance(widget, tk.Text):
        if widget.tag_ranges("sel"):
            widget.delete("sel.first", "sel.last")
        widget.insert("insert", text)


class UnicodeInputBridge:
    """Explicit editing actions; no Windows message hook or keyboard capture."""
    def __init__(self, root):
        self.root = root
        self.install(root)

    def install(self, parent):
        for widget in parent.winfo_children():
            if is_entry(widget) or isinstance(widget, tk.Text):
                widget.bind("<KeyPress>", self.on_key, add=True)
                for event, action in (("<<Paste>>", "paste"), ("<<Copy>>", "copy"), ("<<Cut>>", "cut")):
                    widget.bind(event, lambda e, a=action: self.action(e.widget, a))
                widget.bind("<Button-3>", self.menu)
            self.install(widget)

    def on_key(self, event):
        if event.state & 4:
            action = {65: "all", 67: "copy", 86: "paste", 88: "cut"}.get(event.keycode)
            if action:
                return self.action(event.widget, action)
        if event.state & 1 and event.keysym == "Insert":
            return self.action(event.widget, "paste")

    def action(self, widget, action):
        try:
            if action == "all":
                if is_entry(widget):
                    widget.selection_range(0, "end")
                    widget.icursor("end")
                else:
                    widget.tag_add("sel", "1.0", "end-1c")
            elif action == "paste":
                insert_text(widget, read_clipboard(widget))
            else:
                if is_entry(widget):
                    if not widget.selection_present() or widget.cget("show"):
                        return "break"
                    text = widget.get()[int(widget.index("sel.first")):int(widget.index("sel.last"))]
                else:
                    text = widget.get("sel.first", "sel.last")
                widget.clipboard_clear()
                widget.clipboard_append(text)
                if action == "cut" and editable(widget):
                    widget.delete("sel.first", "sel.last")
        except tk.TclError as exc:
            if action == "paste" and hasattr(self.root, "status"):
                self.root.status.set("粘贴失败：" + str(exc))
        return "break"

    def menu(self, event):
        event.widget.focus_set()
        popup = tk.Menu(event.widget, tearoff=False)
        for label, action in (("复制", "copy"), ("剪切", "cut"), ("粘贴", "paste"), ("全选", "all")):
            popup.add_command(label=label, command=lambda a=action: self.action(event.widget, a))
        try:
            popup.tk_popup(event.x_root, event.y_root)
        finally:
            popup.grab_release()
        return "break"
