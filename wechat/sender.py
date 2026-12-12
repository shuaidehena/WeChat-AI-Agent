"""
微信消息发送模块
通过模拟键盘操作在微信聊天窗口中发送消息

流程:
  1. 激活微信窗口（LLM 调用期间焦点可能已丢失）
  2. 刷新窗口坐标
  3. 点击输入区域获取焦点
  4. 粘贴文本
  5. 按 Enter 发送
"""

import sys
import os
import time
from collections.abc import Callable
import pyautogui
from automation.keyboard import Keyboard
from config.settings import INPUT_REGION
from wechat.screenshot import ScreenCapture
from utils.privacy import display_text

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


class WeChatSender:
    """微信消息发送器

    通过 pyautogui 粘贴 + Enter 方式发送消息到当前聊天窗口。
    不涉及任何 hook、注入或协议逆向。
    """

    OUTGOING_PREFIX = "[自动回复]:"
    # 历史前缀 + 全角冒号变体，用于 OCR 回读时识别「自己的消息」
    OUTGOING_PREFIXES = ("[自动回复]:", "[自动回复]：", "【自动回复】:", "【自动回复】：", "机器人:", "机器人：")

    def __init__(self, outgoing_prefix: str | None = None, send_hotkey: str | None = None):
        self.keyboard = Keyboard(interval=0.02, send_hotkey=send_hotkey)
        self.outgoing_prefix = os.getenv("WECHAT_OUTGOING_PREFIX", self.OUTGOING_PREFIX) if outgoing_prefix is None else outgoing_prefix
        self._window_rect = None
        self._wechat = None
        self._pre_send_guard: Callable[[str], bool] | None = None
        self._ocr = None

    def set_window_rect(self, rect: dict):
        """设置微信窗口坐标"""
        self._window_rect = rect

    def set_wechat(self, wechat):
        """绑定微信窗口对象，发送前自动激活"""
        self._wechat = wechat

    def set_pre_send_guard(self, guard: Callable[[str], bool] | None):
        """绑定发送前身份复核函数。guard(expected_name) 必须明确返回 True。"""
        self._pre_send_guard = guard

    def send(self, text: str, expected_name: str = "") -> bool:
        """
        发送文本消息到微信当前聊天窗口

        Args:
            text: 要发送的消息内容

        Returns:
            bool: 是否发送成功
        """
        if not text or not text.strip():
            print("⚠️ 消息为空，跳过发送")
            return False

        # Older callers preformat with the class default before calling send().
        # An explicit custom/empty prefix must still control the actual payload.
        if self.outgoing_prefix != self.OUTGOING_PREFIX:
            text = text.strip()
            for prefix in self.OUTGOING_PREFIXES:
                if text.startswith(prefix):
                    text = text[len(prefix):].lstrip()
                    break
        text = self.format_outgoing(text, prefix=self.outgoing_prefix)
        if not text:
            return False

        try:
            # 1. 激活微信并刷新坐标（LLM 耗时期间焦点常丢失）
            if not self._ensure_wechat_focus():
                print("⚠️ 无法激活微信窗口，发送中止")
                return False

            # LLM 调用期间用户可能手动切换聊天。必须在点击输入框前重新核对。
            if self._pre_send_guard:
                if not expected_name or not self._pre_send_guard(expected_name):
                    print(f"🛑 发送前身份复核失败，已中止: {expected_name or '(空)'}")
                    return False
            elif expected_name:
                print("🛑 未配置发送前身份复核器，已中止")
                return False

            # 2. 点击输入框获取焦点
            if not self._click_input_area():
                print("⚠️ 输入框定位失败，发送中止")
                return False

            # 3. 不覆盖用户正在编辑的草稿；无法确认输入框为空时安全中止。
            if not self._input_is_empty():
                print("🛑 输入框已有内容或无法确认为空，已保留草稿并中止发送")
                return False

            # 4. 粘贴文本
            if not self.keyboard.write(text):
                return False

            # 5. 发送前再次确认焦点在输入框
            if not self._click_input_area(fine_tune=True):
                print("⚠️ 发送前输入框焦点复核失败，发送中止")
                return False

            # 6. 按 Enter 发送
            if not self.keyboard.press_enter():
                return False

            print(f"✅ 微信已发送: {display_text(text)}")
            return True

        except Exception as e:
            print(f"❌ 发送失败: {e}")
            return False

    @classmethod
    def is_auto_reply(cls, text: str) -> bool:
        """判断 OCR 文本是否为 Agent 自己发出的自动回复"""
        text = (text or "").strip()
        if not text:
            return False
        return any(text.startswith(prefix) for prefix in cls.OUTGOING_PREFIXES)

    @classmethod
    def format_outgoing(cls, text: str, prefix: str | None = None) -> str:
        """发送前统一加前缀，避免重复添加"""
        text = (text or "").strip()
        if not text:
            return ""
        if prefix is None:
            prefix = os.getenv("WECHAT_OUTGOING_PREFIX", cls.OUTGOING_PREFIX)
        if cls.is_auto_reply(text) or (prefix and text.startswith(prefix)):
            return text
        return f"{prefix}{text}"

    def _ensure_wechat_focus(self) -> bool:
        """激活微信窗口并刷新坐标"""
        if self._wechat:
            ensure = getattr(self._wechat, "ensure_connected", None)
            if not (ensure() if callable(ensure) else self._wechat.is_running()):
                print("⚠️ 微信窗口未运行")
                return False
            if not self._wechat.activate():
                return False
            time.sleep(0.12)
            self._window_rect = self._wechat.get_rectangle()
            return self._window_rect.get("width", 0) > 0

        return self._window_rect is not None

    def _click_input_area(self, fine_tune: bool = False) -> bool:
        """点击输入框区域获取焦点"""
        if not self._window_rect:
            print("⚠️ 未设置窗口坐标，无法定位输入框")
            return False

        try:
            left, top, right, bottom = ScreenCapture.get_absolute_region(
                self._window_rect, INPUT_REGION
            )
            if right <= left or bottom <= top:
                print(f"⚠️ 输入框区域无效: ({left},{top})→({right},{bottom})")
                return False

            cx = (left + right) // 2
            cy = (top + bottom) // 2

            pyautogui.moveTo(cx, cy, duration=0)
            pyautogui.click()
            return True

        except Exception as e:
            print(f"⚠️ 点击输入框失败: {e}")
            return False

    def _input_is_empty(self) -> bool:
        """通过输入区截图 OCR 检查草稿；检测失败时按非空处理。"""
        if not self._window_rect:
            return False
        try:
            from wechat.ocr import OCRReader
            from PIL import Image

            region = ScreenCapture.get_absolute_region(self._window_rect, INPUT_REGION)
            image = ScreenCapture().capture(region)
            if isinstance(image, Image.Image):
                if image.height > 80:
                    image = image.crop((0, 0, image.width, image.height - 36))
                # PIL extrema runs in C; inspect every pixel so tiny drafts survive.
                image = image.convert("RGB")
                extrema = image.getextrema()
                if all(low == high for low, high in extrema):
                    color = [low for low, high in extrema]
                    # Restrict the shortcut to known neutral light/dark backgrounds.
                    if max(color) - min(color) < 18 and (min(color) >= 200 or 20 <= min(color) <= 85):
                        return True
            if self._ocr is None:
                self._ocr = OCRReader()
            texts = [str(t).strip() for t in self._ocr.recognize_image(image, raise_on_error=True)]
            return not any(texts)
        except Exception as e:
            print(f"⚠️ 输入框草稿检查失败: {e}")
            return False

    @staticmethod
    def _clear_input():
        """清空输入框残留内容"""
        pyautogui.hotkey("ctrl", "a")
        time.sleep(0.05)
        pyautogui.press("backspace")
        time.sleep(0.05)


# ========== 测试 ==========

if __name__ == "__main__":
    from wechat.window import WeChatWindow

    wechat = WeChatWindow()
    if wechat.find():
        wechat.activate()
        print("\n3 秒后发送测试消息...")
        time.sleep(3)

        sender = WeChatSender()
        sender.set_wechat(wechat)
        sender.send("测试消息——AI自动发送")
