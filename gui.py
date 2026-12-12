"""Desktop entry point: python gui.py (or double-click 启动图形界面.bat)."""
import os
from pathlib import Path
import sys
import argparse
import json
import time


def main(argv=None):
    parser = argparse.ArgumentParser(description="微信助手桌面控制台")
    parser.add_argument("--legacy-tk", action="store_true")
    parser.add_argument("--web-only", action="store_true")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("端口须在 0 到 65535 之间")
    root = Path(__file__).resolve().parent
    os.chdir(root)
    # pythonw has no console streams; existing modules expect reconfigure().
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
    if sys.platform == "win32":
        import ctypes
        import hashlib
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        kernel.CreateMutexW.restype = wintypes.HANDLE
        name = "Local\\WeChatDesktop-" + hashlib.sha256(str(root).lower().encode()).hexdigest()[:20]
        mutex = kernel.CreateMutexW(None, False, name)
        if not mutex:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == 183:
            for _ in range(20):
                try:
                    record = json.loads((root / "storage/web_ui_port.json").read_text(encoding="utf-8"))
                    port = int(record["port"])
                    if not 1 <= port <= 65535:
                        break
                    from desktop.web_server import open_app_window
                    open_app_window(f"http://127.0.0.1:{port}")
                    return
                except (OSError, ValueError, KeyError):
                    time.sleep(.1)
            ctypes.windll.user32.MessageBoxW(None, "控制台已打开，请切换到现有窗口。", "微信助手", 0x40)
            return
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (OSError, AttributeError):
            pass
    try:
        if args.legacy_tk:
            from desktop.app import DesktopApp
            DesktopApp().mainloop()
        else:
            from desktop.web_server import run_web_app
            run_web_app(root, port=args.port, open_browser=not args.web_only)
    except Exception as exc:
        import tkinter as tk
        from tkinter import messagebox
        error_root = tk.Tk()
        error_root.withdraw()
        messagebox.showerror("控制台启动失败", f"{type(exc).__name__}：请检查本机配置文件和 Python 环境。")
        error_root.destroy()
        raise
    finally:
        if sys.platform == "win32":
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel.CloseHandle(mutex)


if __name__ == "__main__":
    main()
