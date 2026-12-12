"""
微信窗口管理模块
负责检测、激活微信窗口，以及获取 UI 控件结构
"""

import sys
import os
import json
import pygetwindow as gw
from pywinauto import Desktop

# 修复 Windows 终端 GBK 编码问题，避免特殊字符导致崩溃
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


class WeChatWindow:
    """微信窗口管理器

    使用 Windows UI Automation (UIA) 接口操作微信窗口，
    不涉及任何 hook、注入或协议逆向。
    """

    # 微信窗口标题关键词（支持中文/英文微信）
    WECHAT_KEYWORDS = ["微信", "WeChat"]

    def __init__(self, window_title: str = "微信"):
        """
        初始化微信窗口管理器

        Args:
            window_title: 微信窗口标题关键词，默认 "微信"
        """
        self.window_title = window_title
        self.find_error = ""
        self._window = None          # pygetwindow 窗口对象
        self._uia_window = None      # pywinauto UIA 窗口对象

    def _matches(self, window):
        import psutil
        import win32process
        import pywintypes
        try:
            if (window.title or "").strip() not in {"微信", "WeChat", "Weixin", self.window_title}:
                return False
            _, pid = win32process.GetWindowThreadProcessId(window._hWnd)
            return psutil.Process(pid).name().lower() in {"wechat.exe", "weixin.exe"}
        except (OSError, psutil.Error, pywintypes.error, RuntimeError, AttributeError):
            return False

    def find(self):
        try:
            matches = [win for win in gw.getAllWindows() if self._matches(win)]
        except Exception as exc:
            self._window = self._uia_window = None
            self.find_error = str(exc)
            return False
        self._window = matches[0] if len(matches) == 1 else None
        self._uia_window = None
        self.find_error = ("检测到多个微信主窗口，请只保留需要操作的窗口再重试" if matches else "未检测到微信主窗口，请先打开并登录微信") if not self._window else ""
        if self._window and os.getenv("WECHAT_VERBOSE_CAPTURE", "0") == "1":
            print(f"已识别微信主窗口：{self._window.title}")
        return self._window is not None

    def ensure_connected(self) -> bool:
        """Validate the process/handle and reconnect after a restart."""
        try:
            if self._window is not None and self._matches(self._window):
                return True
        except Exception:
            pass
        self._window = self._uia_window = None
        return self.find()

    def get_health(self, chat_region_path: str | None = None) -> dict:
        path = os.path.abspath(chat_region_path or os.path.join(os.path.dirname(__file__), "..", "config", "chat_region.json"))
        running = self.ensure_connected()
        rect = self.get_rectangle() if running else None
        calibration = {"exists": os.path.isfile(path), "path": path,
                       "saved_window_size": None, "size_matches": None, "region": None}
        error = self.find_error if not running else ""
        if running and (not rect or rect.get("width", 0) <= 0 or rect.get("height", 0) <= 0):
            error = "Unable to read window rectangle"
            rect = None
        if calibration["exists"]:
            try:
                with open(path, encoding="utf-8") as stream:
                    data = json.load(stream)
                region = {k: data[k] for k in ("left", "top", "right", "bottom")}
                if any(isinstance(v, bool) or not isinstance(v, (float, int)) for v in region.values()):
                    raise ValueError("invalid calibration coordinates")
                if region["right"] <= region["left"] or region["bottom"] <= region["top"]:
                    raise ValueError("invalid calibration rectangle")
                calibration["region"] = region
                saved = data.get("window_size")
                if isinstance(saved, str):
                    saved = [int(v) for v in saved.lower().split("x")]
                if saved is not None:
                    if not isinstance(saved, (list, tuple)) or len(saved) != 2 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0 for v in saved):
                        raise ValueError("invalid saved window size")
                    calibration["saved_window_size"] = list(saved)
                    from config.settings import valid_message_region
                    calibration["region_valid"] = valid_message_region(region, *saved)
                    if rect:
                        calibration["size_matches"] = list(saved) == [rect["width"], rect["height"]]
            except (OSError, ValueError, TypeError, KeyError) as exc:
                error = f"{error}; calibration: {exc}".lstrip("; ")
        try:
            title = self._window.title if running and self._window else ""
        except Exception:
            title = ""
        return {"running": running, "title": title, "rect": rect, "error": error, "calibration": calibration}

    # ========== 窗口激活 ==========

    def activate(self) -> bool:
        """
        激活微信窗口（置于前台）

        需要先调用 find() 找到窗口。

        Returns:
            bool: 是否成功激活
        """
        if not self.ensure_connected():
            print("窗口身份已变化，请重新识别微信")
            return False

        try:
            if self._window.isActive:
                return True
            # 如果窗口最小化，先恢复
            if self._window.isMinimized:
                self._window.restore()
            self._window.activate()
            if os.getenv("WECHAT_VERBOSE_CAPTURE", "0") == "1":
                print(f"✅ 已激活微信窗口: \"{self._window.title}\"")
            return True
        except Exception as e:
            # Windows can deny foreground changes, or report error 0 after
            # activation. Only the actual foreground handle counts as success.
            try:
                if self._window.isActive and not self._window.isMinimized:
                    return True
            except Exception:
                pass
            print("微信未在前台，无法使用截图或键盘操作")
            return False

    # ========== UI 控件树 ==========

    def dump_controls(self, max_depth: int = 3) -> None:
        """
        打印微信窗口的 UI Automation 控件树。

        使用 pywinauto Desktop(backend="uia") 获取控件结构，
        帮助开发者了解微信的 UI 布局，定位输入框、消息区域等控件。

        Args:
            max_depth: 控件树最大打印深度，默认 3 层
        """
        if self._window is None:
            print("❌ 请先调用 find() 找到微信窗口")
            return

        print("\n" + "=" * 60)
        print(f"正在获取微信 UI 控件树...")
        print("=" * 60)

        try:
            # 使用 UIA backend 连接到微信窗口
            desktop = Desktop(backend="uia")
            wechat_uia = desktop.window(handle=self._window._hWnd)

            # 等待窗口就绪
            wechat_uia.wait("exists", timeout=5)

            # 递归打印控件树
            self._print_control_tree(wechat_uia, depth=0, max_depth=max_depth)

            self._uia_window = wechat_uia

        except Exception as e:
            print(f"❌ 获取控件树失败: {e}")
            print("可能原因:")
            print("  1. 微信窗口权限不足（尝试以管理员运行）")
            print("  2. 微信版本过旧，不支持 UIA")
            print("  3. 微信使用了自定义渲染，控件树可能为空")

        print("=" * 60)

    def _print_control_tree(self, element, depth: int, max_depth: int):
        """
        递归打印控件树

        Args:
            element: pywinauto 控件元素
            depth: 当前深度
            max_depth: 最大深度
        """
        if depth > max_depth:
            return

        try:
            # 获取控件基本信息
            ctrl_type = element.element_info.control_type or "Unknown"
            name = element.element_info.name or ""
            class_name = element.element_info.class_name or ""
            automation_id = element.element_info.automation_id or ""

            # 缩进表示层级
            indent = "  " * depth

            # 构建控件描述
            parts = [f"[{ctrl_type}]"]
            if name:
                parts.append(f"name='{name}'")
            if automation_id:
                parts.append(f"id='{automation_id}'")
            if class_name:
                parts.append(f"class='{class_name}'")

            print(f"{indent}{' '.join(parts)}")

            # 递归打印子控件
            children = element.children()
            for child in children:
                self._print_control_tree(child, depth + 1, max_depth)

        except Exception:
            # 某些控件可能无法访问，跳过
            pass

    # ========== 窗口坐标 ==========

    def get_rectangle(self) -> dict:
        """
        获取微信窗口的屏幕坐标

        需要先调用 find() 找到窗口。

        Returns:
            dict: {
                "left": 窗口左上角 X 坐标,
                "top": 窗口左上角 Y 坐标,
                "right": 窗口右下角 X 坐标,
                "bottom": 窗口右下角 Y 坐标,
                "width": 窗口宽度,
                "height": 窗口高度,
            }
            如果窗口未找到，所有值为 0
        """
        if not self.ensure_connected():
            return {"left": 0, "top": 0, "right": 0, "bottom": 0, "width": 0, "height": 0}

        try:
            # 确保窗口不是最小化状态（否则坐标可能不准确）
            if self._window.isMinimized:
                self._window.restore()

            left = self._window.left
            top = self._window.top
            right = self._window.right
            bottom = self._window.bottom
            width = self._window.width
            height = self._window.height

            if os.getenv("WECHAT_VERBOSE_CAPTURE", "0") == "1":
                print(f"📐 微信窗口坐标: ({left}, {top}, {right}, {bottom}), {width}x{height}")

            return {
                "left": left,
                "top": top,
                "right": right,
                "bottom": bottom,
                "width": width,
                "height": height,
            }
        except Exception as e:
            print(f"❌ 获取窗口坐标失败: {e}")
            return {"left": 0, "top": 0, "right": 0, "bottom": 0, "width": 0, "height": 0}

    # ========== 工具方法 ==========

    def is_running(self) -> bool:
        """检查微信是否在运行（不打印详细信息）"""
        return self.find()

    def get_uia_window(self):
        """
        获取 pywinauto UIA 窗口对象，供 sender 等模块使用

        Returns:
            pywinauto 窗口对象，未初始化返回 None
        """
        if self._uia_window is None:
            desktop = Desktop(backend="uia")
            self._uia_window = desktop.window(handle=self._window._hWnd)
            self._uia_window.wait("exists", timeout=5)
        return self._uia_window


# ========== 快速测试入口 ==========

if __name__ == "__main__":
    """直接运行此文件可以测试窗口检测功能"""
    wechat = WeChatWindow()

    # Step 3: 检测微信窗口
    if wechat.find():
        # Step 3: 激活微信窗口
        wechat.activate()

        # Step 4: 打印控件树
        wechat.dump_controls(max_depth=2)
    else:
        print("\n请启动微信后重试。")
