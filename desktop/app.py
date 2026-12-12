"""Tk desktop console; operations execute only after explicit button clicks."""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from tkinter.scrolledtext import ScrolledText

from desktop.data import (ROOT, PROVIDERS, contacts, history_page, read_env,
                          read_json, save_models, save_preferences, save_identity)
from desktop.tasks import TaskManager
from desktop.review_views import ReviewViews
from utils.atomic_io import write_json_atomic

BG = "#f4f6fa"
INK = "#1d2b3f"
ACCENT = "#236b58"


class DesktopApp(ReviewViews, tk.Tk):
    def __init__(self, root_dir=ROOT):
        super().__init__()
        self.root_dir = Path(root_dir)
        self.title("微信助手 · 本地控制台")
        self.geometry("1180x800")
        self.minsize(1040, 780)
        self.configure(bg=BG)
        self.tasks = TaskManager()
        self.draft_tasks = TaskManager()
        self.inbox = read_json(self.root_dir / 'storage/reply_inbox.json', [])
        self.read_events = queue.Queue()
        self.read_token = 0
        self.contact_rows = {}
        self.current_contact = None
        self.page_number = 0
        self.total_pages = 1
        self.records = {}
        self.task_record = None
        self.task_failed = False
        self.task_started = self.stage_started = time.monotonic()
        self.stage_text = ""
        self.stage_key = None
        self.stage_limit = None
        self.closing = False
        self.task_history = read_json(self.root_dir / "storage/desktop_tasks.json", []) or []
        # An old process is never resumed or assumed to still be running.
        for record in self.task_history:
            if record.get("status") == "运行中":
                record["status"] = "上次未正常结束"
        prefs = read_json(self.root_dir / "storage/desktop_settings.json", {}) or {}
        self.account = tk.StringVar(value=prefs.get("account_dir", ""))
        self.interval = tk.StringVar(value=str(prefs.get("interval", 2)))
        self.status = tk.StringVar(value="就绪 · 所有操作由你手动启动")
        self._styles()
        self._layout()
        from desktop.input_compat import UnicodeInputBridge
        self.input_bridge = UnicodeInputBridge(self)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(120, self.poll)
        self.refresh_contacts()

    def _styles(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", font=("Microsoft YaHei UI", 10))
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=INK)
        style.configure("Heading.TLabel", font=("Microsoft YaHei UI", 23, "bold"))
        style.configure("Sub.TLabel", foreground="#65758a")
        style.configure("TLabelframe", background=BG, bordercolor="#dce3ec")
        style.configure("TLabelframe.Label", background=BG, foreground=INK,
                        font=("Microsoft YaHei UI", 11, "bold"))
        style.configure("TButton", padding=(14, 9), background="#e6ecf2", foreground=INK)
        style.map("TButton", background=[("active", "#d4e0ed")])
        style.configure("Accent.TButton", background=ACCENT, foreground="white")
        style.map("Accent.TButton", background=[("active", "#185241")])
        style.configure("Danger.TButton", foreground="#a62637")
        style.configure("Treeview", rowheight=34, background="white", fieldbackground="white", foreground=INK)
        style.configure("Treeview.Heading", padding=8, font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("TEntry", padding=7)

    def _layout(self):
        sidebar = tk.Frame(self, bg="#182c32", width=200)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        tk.Label(sidebar, text="微信助手", font=("Microsoft YaHei UI", 21, "bold"),
                 bg="#182c32", fg="white").pack(anchor="w", padx=24, pady=(30, 2))
        tk.Label(sidebar, text="本地控制台 / 01", bg="#182c32", fg="#9bb9bd").pack(anchor="w", padx=25, pady=(0, 30))
        self.nav_buttons, self.pages = {}, {}
        host = ttk.Frame(self, padding=(28, 20))
        host.pack(side="top", fill="both", expand=True)
        self.body = ttk.Frame(host)
        self.body.pack(fill="both", expand=True)
        self.body.rowconfigure(0, weight=1)
        self.body.columnconfigure(0, weight=1)
        for label, builder in (("聊天提取", self._extract_page), ("联系人与记录", self._contacts_page),
                               ("我的画像", self._personal_page), ("AI 助手", self._agent_page), ("设置", self._settings_page),
                               ("任务记录", self._tasks_page)):
            button = tk.Button(sidebar, text=label, anchor="w", padx=25, pady=14,
                               font=("Microsoft YaHei UI", 10),
                               bd=0, bg="#182c32", fg="#c9d9dc", activebackground="#2a454a",
                               activeforeground="white", command=lambda key=label: self.show(key))
            button.pack(fill="x", padx=10, pady=3)
            self.nav_buttons[label] = button
            page = ttk.Frame(self.body)
            page.grid(row=0, column=0, sticky="nsew")
            self.pages[label] = page
            builder(page)
        tk.Label(sidebar, text="数据保存在本机\n模型分析按设置调用服务", justify="left",
                 bg="#182c32", fg="#9bb9bd", font=("Microsoft YaHei UI", 9)).pack(side="bottom", anchor="w", padx=24, pady=25)
        footer = ttk.Frame(host)
        footer.pack(fill="x", pady=(12, 0))
        ttk.Label(footer, textvariable=self.status, wraplength=690).pack(side="left")
        self.spinner = ttk.Progressbar(footer, mode="indeterminate", length=100)
        self.spinner.pack(side="right", padx=8)
        self.show("聊天提取")

    def title_block(self, parent, title, subtitle):
        ttk.Label(parent, text=title, style="Heading.TLabel").pack(anchor="w")
        ttk.Label(parent, text=subtitle, style="Sub.TLabel", wraplength=820).pack(anchor="w", pady=(6, 22))

    def card(self, parent, title):
        frame = ttk.LabelFrame(parent, text=title, padding=18)
        frame.pack(fill="x", pady=(0, 16))
        return frame

    def button(self, parent, text, command, primary=False):
        button = ttk.Button(parent, text=text, command=command, style="Accent.TButton" if primary else "TButton")
        button.pack(side="left", padx=(0, 10), pady=4)
        return button

    def _extract_page(self, page):
        self.title_block(page, "提取一段对话", "使用已接入的 WeChatMsg 读取本机历史与增量记录。当前支持微信 3.x 数据格式。")
        card = self.card(page, "01  选择联系人")
        self.lookup_mode = tk.StringVar(value="备注 / 昵称")
        row = ttk.Frame(card)
        row.pack(fill="x")
        ttk.Combobox(row, textvariable=self.lookup_mode, values=("备注 / 昵称", "微信内部 ID"),
                     state="readonly", width=15).pack(side="left", padx=(0, 10))
        self.contact_input = tk.StringVar()
        ttk.Entry(row, textvariable=self.contact_input).pack(side="left", fill="x", expand=True)
        ttk.Label(card, text="备注或昵称按完整名称匹配；同名时切换到微信内部 ID。", style="Sub.TLabel").pack(anchor="w", pady=(10, 8))
        row = ttk.Frame(card)
        row.pack(fill="x")
        self.button(row, "开始提取", self.extract, True)
        self.button(row, "提取当前聊天", lambda: self.extract(current=True))
        self.button(row, "停止当前任务", self.stop)
        ttk.Label(card, text="“当前聊天”会激活微信并读取标题；多账号请先在设置中选择账号目录。", style="Sub.TLabel").pack(anchor="w", pady=(10, 0))
        card = self.card(page, "02  提取结果")
        self.result_text = tk.StringVar(value="尚未开始提取\n\n完成后，这里会显示联系人、消息条数、起止时间与保存位置。")
        ttk.Label(card, textvariable=self.result_text, wraplength=790, justify="left").pack(anchor="w", pady=8)
        row = ttk.Frame(card)
        row.pack(fill="x", pady=(10, 0))
        self.result_button = self.button(row, "查看聊天记录", self.view_result)
        self.result_button.state(["disabled"])
        self.button(row, "生成好友画像", lambda: self.generate_friend_profile(from_result=True))
        self.button(row, "打开历史文件夹", lambda: self.open_path(self.root_dir / "storage/history"))
        ttk.Label(page, text="只提取本机已有记录。提取本身不调用模型，也不会发送微信消息。", style="Sub.TLabel").pack(anchor="w", pady=6)
        self.last_result = None

    def _contacts_page(self, page):
        self.title_block(page, "联系人与聊天记录", "消息按最新到最旧排列，可按关键词、日期和发送方筛选。每页显示 100 条。")
        row = ttk.Frame(page)
        row.pack(fill="x", pady=(0, 10))
        self.contact_choice = tk.StringVar()
        self.contact_combo = ttk.Combobox(row, textvariable=self.contact_choice, state="readonly")
        self.contact_combo.pack(side="left", fill="x", expand=True)
        self.contact_combo.bind("<<ComboboxSelected>>", lambda e: self.select_contact())
        self.button(row, "刷新联系人", self.refresh_contacts)
        self.button(row, "查看已有画像", self.view_profile)
        row = ttk.Frame(page)
        row.pack(fill="x", pady=(0, 8))
        self.button(row, "生成 / 更新好友画像", self.generate_friend_profile, True)
        self.button(row, "核对证据与纠正", self.evidence_review)
        self.button(row, "试写回复", self.try_reply)
        self.button(row, "对比所选消息的回复", self.compare_message)
        self.contact_summary = tk.StringVar(value="请选择联系人")
        ttk.Label(page, textvariable=self.contact_summary, style="Sub.TLabel", wraplength=820).pack(anchor="w", pady=(0, 12))
        row = ttk.Frame(page)
        row.pack(fill="x", pady=(0, 8))
        self.keyword = tk.StringVar()
        self.sender = tk.StringVar(value="全部")
        self.date_start, self.date_end = tk.StringVar(), tk.StringVar()
        ttk.Label(row, text="关键词").pack(side="left")
        ttk.Entry(row, textvariable=self.keyword, width=16).pack(side="left", padx=6)
        ttk.Combobox(row, textvariable=self.sender, values=("全部", "我", "对方"), state="readonly", width=6).pack(side="left", padx=(0, 8))
        ttk.Label(row, text="日期").pack(side="left")
        ttk.Entry(row, textvariable=self.date_start, width=11).pack(side="left", padx=5)
        ttk.Label(row, text="至").pack(side="left")
        ttk.Entry(row, textvariable=self.date_end, width=11).pack(side="left", padx=5)
        self.button(row, "筛选", lambda: self.load_history(0))
        ttk.Label(page, text="日期格式：YYYY-MM-DD，留空表示不限。双击记录查看全文。", style="Sub.TLabel").pack(anchor="w", pady=(0, 8))
        box = ttk.Frame(page)
        box.pack(fill="both", expand=True)
        self.messages = ttk.Treeview(box, columns=("time", "sender", "text"), show="headings", height=7)
        for key, name, width in (("time", "时间", 185), ("sender", "发送方", 85), ("text", "消息", 470)):
            self.messages.heading(key, text=name)
            self.messages.column(key, width=width, minwidth=50, stretch=key == "text")
        self.messages.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(box, command=self.messages.yview)
        scroll.pack(side="right", fill="y")
        self.messages.configure(yscrollcommand=scroll.set)
        self.messages.bind("<Double-1>", self.view_message)
        row = ttk.Frame(page)
        row.pack(fill="x", pady=(12, 0))
        self.prev_button = self.button(row, "上一页", lambda: self.load_history(self.page_number - 1))
        self.next_button = self.button(row, "下一页", lambda: self.load_history(self.page_number + 1))
        self.page_label = tk.StringVar(value="暂无记录")
        ttk.Label(row, textvariable=self.page_label).pack(side="left", padx=8)

    def _personal_page(self, page):
        self.title_block(page, "我的画像", "身份资料决定“我是谁”，聊天画像决定“我如何说话”。助手会自动加载两者，无需手动复制。")
        card = self.card(page, "身份资料")
        profile = read_json(self.root_dir / "storage/profile.json", {}) or {}
        self.identity_vars = {}
        for key, label, value in (("name", "姓名 / 称呼", profile.get("name", "")),
                                  ("current_status", "身份 / 当前状态", profile.get("current_status", "")),
                                  ("hobbies", "爱好（逗号分隔）", "，".join(profile.get("hobbies", [])))):
            row = ttk.Frame(card)
            row.pack(fill="x", pady=3)
            ttk.Label(row, text=label, width=17).pack(side="left")
            variable = tk.StringVar(value=value)
            self.identity_vars[key] = variable
            ttk.Entry(row, textvariable=variable).pack(side="left", fill="x", expand=True)
        row = ttk.Frame(card)
        row.pack(fill="x", pady=(5, 0))
        self.button(row, "保存身份资料", self.save_my_identity, True)
        self.button(row, "查看回复调用内容", self.view_used_profile)
        card = self.card(page, "从聊天记录学习本人风格")
        row = ttk.Frame(card)
        row.pack(fill="x")
        self.personal_use_llm = tk.BooleanVar(value=True)
        self.button(row, "生成模型画像", lambda: self.generate_personal_profile(True), True)
        self.button(row, "刷新本地统计", lambda: self.generate_personal_profile(False))
        self.button(row, "恢复上一版", self.restore_style)
        self.personal_summary = tk.StringVar()
        ttk.Label(card, textvariable=self.personal_summary, style="Sub.TLabel", wraplength=780).pack(anchor="w", pady=(8, 5))
        self.personal_preview = ScrolledText(card, height=7, wrap="word", font=("Microsoft YaHei UI", 10), padx=10, pady=8)
        self.personal_preview.pack(fill="both", expand=True)
        self.personal_preview.configure(state="disabled")
        ttk.Label(page, text="保存身份资料后，重新启动助手即可使用。聊天画像会在生成回复时自动读取。", style="Sub.TLabel", wraplength=820).pack(anchor="w")
        self.refresh_personal()

    def _agent_page(self, page):
        self.title_block(page, "AI 助手", "手动启动监听与回复。预览模式会生成回复，并按现有流程更新记忆，但不发送微信消息。")
        card = self.card(page, "运行控制")
        ttk.Label(card, text="启动时会加载记忆、同步个人风格与好友画像，可能调用已配置的模型。", wraplength=780).pack(anchor="w", pady=(0, 15))
        row = ttk.Frame(card)
        row.pack(fill="x", pady=(0, 8))
        self.goal_contact = tk.StringVar()
        self.goal_combo = ttk.Combobox(row, textvariable=self.goal_contact, width=16, state="readonly")
        self.goal_combo.pack(side="left", padx=(0, 6))
        self.goal_once = tk.BooleanVar(value=True)
        ttk.Checkbutton(row, text="仅下一条", variable=self.goal_once).pack(side="left")
        ttk.Label(row, text="当前聊天目标（可选）").pack(side="left", padx=(0, 8))
        self.conversation_goal = tk.StringVar()
        ttk.Entry(row, textvariable=self.conversation_goal).pack(side="left", fill="x", expand=True)
        row = ttk.Frame(card)
        row.pack(fill="x")
        self.button(row, "启动预览", lambda: self.start_agent(False), True)
        self.button(row, "启用自动发送…", lambda: self.start_agent(True))
        self.button(row, "停止助手", self.stop)
        ttk.Label(card, text="运行状态和日志可在“任务记录”查看。关闭控制台时会先停止当前任务。", style="Sub.TLabel", wraplength=780).pack(anchor="w", pady=(15, 0))
        card = self.card(page, "聊天区域")
        ttk.Label(card, text="窗口尺寸或缩放变化后，可重新框选聊天区域。请先打开微信。", wraplength=780).pack(anchor="w")
        self.button(card, "打开区域校准", self.calibrate)
        card = self.card(page, "回复预览 / 待确认问题")
        row = ttk.Frame(card)
        row.pack(fill="x")
        self.button(row, "打开联系人待处理列表", self.open_inbox)
        self.reply_preview = ScrolledText(card, height=5, wrap="word", font=("Microsoft YaHei UI", 10), padx=10, pady=8)
        self.reply_preview.pack(fill="both", expand=True)
        self.reply_preview.insert("1.0", "启动预览后显示推荐回复、可选备选或需要你补充的问题。待确认问题和备选不会自动发送。")
        self.reply_preview.configure(state="disabled")

    def _settings_page(self, page):
        self.title_block(page, "设置", "设置只影响之后启动的任务。现有环境变量的优先级高于模型配置文件。")
        card = self.card(page, "本机微信")
        row = ttk.Frame(card)
        row.pack(fill="x")
        ttk.Label(row, text="账号目录").pack(side="left", padx=(0, 10))
        ttk.Entry(row, textvariable=self.account).pack(side="left", fill="x", expand=True)
        self.button(row, "选择目录", self.choose_account)
        row = ttk.Frame(card)
        row.pack(fill="x", pady=(6, 0))
        ttk.Label(row, text="轮询间隔（秒）").pack(side="left", padx=(0, 10))
        ttk.Entry(row, textvariable=self.interval, width=10).pack(side="left")
        self.button(row, "保存本机设置", self.save_local)
        card = self.card(page, "模型配置")
        ttk.Label(card, text="API Key 输入框始终不回显旧密钥；留空保留原值。模型名留空使用服务商默认值。", style="Sub.TLabel", wraplength=790).pack(anchor="w", pady=(0, 12))
        values = read_env(self.root_dir / ".env")
        grid = ttk.Frame(card)
        grid.pack(fill="x")
        for col, title in enumerate(("用途", "服务商", "模型名", "新 API Key")):
            ttk.Label(grid, text=title).grid(row=0, column=col, sticky="w", padx=(0, 10), pady=4)
        self.model_vars = {}
        for i, (task, name) in enumerate((("CHAT", "聊天回复"), ("MEMORY", "记忆提取"), ("PROFILE", "好友画像")), 1):
            ttk.Label(grid, text=name).grid(row=i, column=0, sticky="w", padx=(0, 15), pady=6)
            provider = tk.StringVar(value=values.get(f"LLM_{task}_PROVIDER", values.get("LLM_PROVIDER", "deepseek")))
            model = tk.StringVar(value=values.get(f"LLM_{task}_MODEL", ""))
            key = tk.StringVar()
            ttk.Combobox(grid, textvariable=provider, values=PROVIDERS, state="readonly", width=11).grid(row=i, column=1, padx=(0, 10))
            ttk.Entry(grid, textvariable=model, width=21).grid(row=i, column=2, padx=(0, 10), sticky="ew")
            ttk.Entry(grid, textvariable=key, show="●", width=21).grid(row=i, column=3, sticky="ew")
            self.model_vars.update({f"LLM_{task}_PROVIDER": provider, f"LLM_{task}_MODEL": model, f"LLM_{task}_API_KEY": key})
        grid.columnconfigure(2, weight=1)
        grid.columnconfigure(3, weight=1)
        self.button(card, "保存模型配置", self.save_model_settings)
        ttk.Label(page, text="保存后，新的设置将在下次启动操作时使用。", style="Sub.TLabel", wraplength=820).pack(anchor="w")

    def _tasks_page(self, page):
        self.title_block(page, "任务记录", "任务结果保存在本机。下方运行日志仅在当前窗口保留，不写入任务历史。")
        self.history_tree = ttk.Treeview(page, columns=("time", "task", "status", "seconds"), show="headings", height=4)
        for key, label, width in (("time", "开始时间", 170), ("task", "操作", 300), ("status", "状态", 100), ("seconds", "总耗时", 80)):
            self.history_tree.heading(key, text=label)
            self.history_tree.column(key, width=width)
        self.history_tree.pack(fill="x", pady=(0, 12))
        row = ttk.Frame(page)
        row.pack(fill="x", pady=(0, 8))
        self.button(row, "停止当前任务", self.stop)
        self.button(row, "强制结束…", self.force_stop)
        self.task_progress_text = tk.StringVar(value="画像任务会显示当前步骤、步骤耗时和总耗时。模型等待最多 30 秒。")
        ttk.Label(page, textvariable=self.task_progress_text, wraplength=820).pack(anchor="w", pady=(0, 10))
        self.logs = ScrolledText(page, height=10, bg="#15272d", fg="#d2e6df", insertbackground="white", bd=0,
                                 font=("Microsoft YaHei UI", 10), wrap="word", state="disabled", padx=14, pady=14)
        self.logs.pack(fill="both", expand=True)
        self.refresh_tasks()

    def show(self, name):
        self.pages[name].tkraise()
        # Hidden pages must not retain keyboard focus.
        self.pages[name].focus_set()
        for key, button in self.nav_buttons.items():
            button.configure(bg="#2b494b" if key == name else "#182c32", fg="white" if key == name else "#c9d9dc")

    def begin(self, operation, label, **options):
        if self.tasks.busy:
            messagebox.showinfo("已有任务运行", "请先停止或等待当前任务完成。", parent=self)
            return False
        try:
            self.tasks.start(operation, **options)
        except (OSError, RuntimeError) as exc:
            messagebox.showerror("无法启动", str(exc), parent=self)
            return False
        self.task_record = {"time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "task": label, "status": "运行中"}
        self.task_history.append(self.task_record)
        self.task_failed = False
        self.task_started = self.stage_started = time.monotonic()
        self.stage_text, self.stage_limit = "准备启动", None
        self.stage_key = None
        self.status.set(label + " · 正在运行")
        self.spinner.start(12)
        self.log("开始：" + label)
        self.refresh_tasks(save=True)
        return True

    def extract(self, current=False):
        value = self.contact_input.get().strip()
        if not current and not value:
            messagebox.showinfo("填写联系人", "请输入完整的微信备注、昵称或微信内部 ID。", parent=self)
            return
        key = "wxid" if self.lookup_mode.get() == "微信内部 ID" else "name"
        options = {} if current else {key: value}
        if self.begin("extract", "提取当前聊天" if current else f"提取聊天：{value}",
                      account_dir=self.account.get().strip(), **options):
            self.last_result = None
            self.result_button.state(["disabled"])
            self.result_text.set("正在提取，请稍候…\n任务结束后会显示结果。")

    def start_agent(self, send):
        if self.tasks.busy:
            self.begin("agent", "助手")
            return
        try:
            interval = float(self.interval.get())
            if not 0.2 <= interval <= 3600:
                raise ValueError()
        except ValueError:
            messagebox.showerror("间隔无效", "请在设置中填写 0.2 到 3600 秒。", parent=self)
            return
        target = self.contact_rows.get(self.goal_contact.get())
        if self.conversation_goal.get().strip() and not target:
            messagebox.showinfo("选择目标联系人", "请为聊天目标选择联系人。", parent=self)
            return
        if send and not messagebox.askyesno("启用自动发送", "助手将监听微信并自动向联系人发送生成的回复。\n确认启用自动发送？", parent=self):
            return
        if self.begin("agent", "助手 · 自动发送" if send else "助手 · 预览（不发送）", send=send, interval=interval, goal=self.conversation_goal.get().strip(), goal_friend_id=target["id"] if target else "", goal_once=self.goal_once.get()):
            self.show("AI 助手")

    def generate_friend_profile(self, from_result=False):
        selected = self.current_contact
        if from_result:
            selected = {"id": self.last_result["friend_id"], "name": self.last_result["display_name"]} if self.last_result else None
        if not selected:
            messagebox.showinfo("选择联系人", "请先提取聊天记录，并选择需要生成画像的联系人。", parent=self)
            return
        if self.begin("friend_profile", "生成好友画像：" + selected["name"], friend_id=selected["id"], name=selected["name"]):
            self.show("任务记录")

    def save_my_identity(self):
        try:
            save_identity({key: variable.get() for key, variable in self.identity_vars.items()}, self.root_dir)
            self.status.set("身份资料已保存 · 重新启动助手后使用")
            return True
        except (ValueError, OSError) as exc:
            messagebox.showerror("保存失败", str(exc), parent=self)
            return False

    def refresh_personal(self):
        from personal.style_schema import PersonalStyle
        try:
            data = read_json(self.root_dir / "storage/personal/my_style.json", {}) or {}
            style = PersonalStyle.from_dict(data)
            text = style.get_profile_text(include_samples=True) or "暂无聊天画像。先提取聊天记录，再点击生成 / 更新我的画像。"
            self.personal_summary.set(f"本人消息：{style.message_count} 条 · 来源：{len(style.sources)} 个联系人 · 更新时间：{data.get('updated_time') or '尚未生成'}")
            self.personal_preview.configure(state="normal")
            self.personal_preview.delete("1.0", "end")
            self.personal_preview.insert("1.0", text)
            self.personal_preview.configure(state="disabled")
        except (ValueError, OSError, TypeError) as exc:
            self.personal_summary.set("读取画像失败：" + str(exc))

    def restore_style(self):
        if self.tasks.busy:
            messagebox.showinfo("恢复画像", "请先结束当前任务。", parent=self)
            return
        from personal.style_storage import StyleStorage
        try:
            StyleStorage(str(self.root_dir / "storage/personal/my_style.json")).restore_previous()
            self.refresh_personal()
            self.status.set("已恢复上一版个人画像")
        except (OSError, ValueError) as exc:
            messagebox.showerror("恢复画像", str(exc), parent=self)

    def generate_personal_profile(self, use_model=None):
        self.begin("personal_profile", "生成我的聊天画像", use_llm=self.personal_use_llm.get() if use_model is None else use_model)

    def view_used_profile(self):
        from agent.prompt import PromptBuilder
        from personal.style_schema import PersonalStyle
        try:
            identity = read_json(self.root_dir / "storage/profile.json", {}) or {}
            style = PersonalStyle.from_dict(read_json(self.root_dir / "storage/personal/my_style.json", {}) or {})
            builder = PromptBuilder()
            text = builder._build_role(identity) + "\n\n" + (builder._build_personal_style(style) or "尚无聊天画像")
            self.text_window("回复时自动调用的个人画像（本地预览）", text)
        except (OSError, ValueError, TypeError) as exc:
            messagebox.showerror("预览失败", str(exc), parent=self)

    def calibrate(self):
        if self.begin("calibrate", "聊天区域校准"):
            self.iconify()

    def stop(self):
        if self.tasks.busy:
            self.tasks.stop()
            self.status.set("正在停止 · 等待当前操作退出；若长时间无响应，可在任务记录中强制结束")

    def force_stop(self):
        if self.tasks.busy and messagebox.askyesno("强制结束", "将中断当前操作，未完成结果可能无法保存。确认强制结束？", parent=self):
            self.tasks.force_stop()

    def log(self, text):
        self.logs.configure(state="normal")
        self.logs.insert("end", text + "\n")
        if int(self.logs.index("end-1c").split(".")[0]) > 1500:
            self.logs.delete("1.0", "200.0")
        self.logs.see("end")
        self.logs.configure(state="disabled")

    def poll(self):
        self.poll_drafts()
        try:
            for _ in range(100):
                kind, payload = self.tasks.events.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "event":
                    if payload["kind"] == "stage":
                        self.stage_text = payload["text"]
                        self.stage_key = payload.get("stage")
                        self.stage_started = time.monotonic()
                        self.stage_limit = payload.get("limit_seconds")
                        if not self.tasks.stopping:
                            self.status.set(payload["text"])
                        self.log(payload["text"])
                    elif payload["kind"] == "stage_done":
                        self.task_record.setdefault("stages", []).append(payload)
                        if self.stage_key == payload["stage"]:
                            self.stage_key = None
                        self.log(f"完成：{payload['text']} · {payload['seconds']:.2f} 秒")
                    elif payload["kind"] in ("profile_timing", "extract_timing"):
                        self.task_record["stages"] = payload["stages"]
                        self.task_record["worker_seconds"] = payload["seconds"]
                    elif payload["kind"] == "error":
                        self.task_failed = True
                        self.result_text.set("操作失败：" + payload["text"])
                        self.log(payload["text"])
                    elif payload["kind"] == "result":
                        self.last_result = payload
                        self.result_button.state(["!disabled"])
                        self.result_text.set(f"{payload['display_name']}  ·  {payload['message_count']} 条消息\n"
                                             f"微信内部 ID：{payload['wxid']}\n"
                                             f"起始：{payload.get('time_start') or '无'}\n最新：{payload.get('time_end') or '无'}\n"
                                             f"保存至：{payload['path']}")
                        self.refresh_contacts()
                    elif payload["kind"] == "profile_result":
                        self.log(payload["text"] + " · 可返回联系人页面查看")
                        self.refresh_contacts()
                    elif payload["kind"] == "personal_result":
                        self.refresh_personal()
                        self.log(f"{payload['text']} · {payload['message_count']} 条 · {payload['mode']}")
                    elif payload["kind"] == "reply_preview":
                        self.add_inbox(payload)
                        target = self.contact_rows.get(self.goal_contact.get(), {})
                        if (payload.get("goal_consumed") and target.get("id") == payload.get("friend_id")
                                and self.conversation_goal.get().strip() == payload.get("goal")):
                            self.conversation_goal.set("")
                        text = ("需要你确认：\n" + payload["clarification"]) if payload.get("clarification") else ("推荐回复：\n" + payload.get("reply", ""))
                        if payload.get("alternative"):
                            text += "\n\n备选回复（不会自动发送）：\n" + payload["alternative"]
                        self.reply_preview.configure(state="normal")
                        self.reply_preview.delete("1.0", "end")
                        self.reply_preview.insert("1.0", (payload.get("friend_name", "") + "  " + payload.get("incoming", "")).strip() + "\n" + text)
                        self.reply_preview.configure(state="disabled")
                elif kind == "exit":
                    state = "失败" if self.task_failed else "已停止" if self.tasks.stopping or payload == 130 else "成功" if payload == 0 else "失败"
                    self.task_record["status"] = state
                    self.task_record["ended"] = datetime.now().isoformat(timespec="seconds")
                    seconds = time.monotonic() - self.task_started
                    self.task_record["seconds"] = round(seconds, 3)
                    if self.stage_key and self.stage_key != "complete":
                        self.task_record.setdefault("stages", []).append({
                            "stage": self.stage_key, "text": self.stage_text,
                            "seconds": round(time.monotonic() - self.stage_started, 3),
                            "completed": False})
                    self.task_progress_text.set(f"{self.task_record['task']} · {state} · 总耗时 {seconds:.1f} 秒")
                    self.tasks.release()
                    self.spinner.stop()
                    self.status.set(self.task_record["task"] + " · " + state)
                    self.log("任务结束：" + state)
                    if self.task_record["task"].startswith("提取") and not self.last_result and not self.task_failed:
                        self.result_text.set("提取" + state + "。详情见任务记录。")
                    self.refresh_tasks(save=True)
                    if self.task_record["task"] == "聊天区域校准":
                        self.deiconify()
                    if self.closing:
                        self.destroy()
                        return
        except queue.Empty:
            pass
        if self.tasks.busy and not self.tasks.stopping and not self.task_failed:
            now = time.monotonic()
            limit = f" / 最多 {self.stage_limit} 秒" if self.stage_limit else ""
            text = f"{self.stage_text} · 本步骤 {now - self.stage_started:.1f} 秒{limit} · 总计 {now - self.task_started:.1f} 秒"
            self.task_progress_text.set(text)
            self.status.set(text)
        try:
            for _ in range(50):
                token, kind, payload = self.read_events.get_nowait()
                if token != self.read_token:
                    continue
                if kind == "contacts":
                    self._apply_contacts(payload)
                elif kind == "history":
                    self._apply_history(payload)
                elif kind == "error":
                    self.page_label.set("读取失败")
                    messagebox.showerror("读取失败", payload, parent=self)
        except queue.Empty:
            pass
        self.after(120, self.poll)

    def refresh_tasks(self, save=False):
        self.history_tree.delete(*self.history_tree.get_children())
        for record in reversed(self.task_history[-100:]):
            seconds = f"{record['seconds']:.1f} 秒" if "seconds" in record else "—"
            self.history_tree.insert("", "end", values=(record["time"], record["task"], record["status"], seconds))
        if save:
            try:
                write_json_atomic(str(self.root_dir / "storage/desktop_tasks.json"), self.task_history[-100:])
            except OSError as exc:
                self.log("任务记录保存失败：" + str(exc))

    def background_read(self, kind, function):
        self.read_token += 1
        token = self.read_token
        def work():
            try:
                self.read_events.put((token, kind, function()))
            except Exception as exc:
                self.read_events.put((token, "error", str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def refresh_contacts(self):
        self.background_read("contacts", lambda: contacts(self.root_dir))

    def _apply_contacts(self, rows):
        self.contact_rows = {f"{row['name']}  ·  {row['id']}": row for row in rows}
        self.contact_combo.configure(values=list(self.contact_rows))
        self.goal_combo.configure(values=list(self.contact_rows))
        selected = next((key for key, row in self.contact_rows.items() if self.current_contact and row["id"] == self.current_contact["id"]), None)
        if getattr(self, "result_to_view", None):
            selected = next((key for key, row in self.contact_rows.items() if row["id"] == self.result_to_view), selected)
            self.result_to_view = None
        self.contact_choice.set(selected or next(iter(self.contact_rows), ""))
        self.select_contact()

    def select_contact(self):
        self.current_contact = self.contact_rows.get(self.contact_choice.get())
        if not self.current_contact:
            self.contact_summary.set("暂无已提取联系人，请先到聊天提取页面开始。")
            self.messages.delete(*self.messages.get_children())
            self.page_label.set("暂无记录")
            return
        row = self.current_contact
        self.contact_summary.set(f"{row['name']}  ·  {row['count']} 条  ·  最新：{row['latest']}  ·  {row['wxid']}")
        profile = read_json(self.root_dir / "storage/profiles" / (row["id"] + ".json"), {}) or {}
        meta_path = self.root_dir / "storage/history_meta" / (row["id"] + ".json")
        extracted = datetime.fromtimestamp(meta_path.stat().st_mtime).strftime("%Y-%m-%d %H:%M") if meta_path.is_file() else "未知"
        baseline = profile.get("history_records_seen")
        delta = row["count"] - baseline if isinstance(baseline,int) and isinstance(row["count"],int) else None
        growth = f" · 提取条数较画像时 {delta:+d}" if delta is not None else ""
        self.contact_summary.set(self.contact_summary.get() + f"\n上次提取 {extracted} · 画像更新 {profile.get('updated_time') or '尚无记录'}{growth}")
        self.load_history(0)

    def load_history(self, number):
        if not self.current_contact:
            return
        self.page_number = max(0, number)
        path = Path(self.current_contact["path"])
        options = dict(keyword=self.keyword.get().strip(), sender=self.sender.get(),
                       start=self.date_start.get().strip(), end=self.date_end.get().strip(), page=self.page_number)
        self.page_label.set("正在读取…")
        self.background_read("history", lambda: history_page(path, **options))

    def _apply_history(self, payload):
        rows, total, invalid = payload
        self.total_pages = max(1, (total + 99) // 100)
        if self.page_number >= self.total_pages:
            self.load_history(self.total_pages - 1)
            return
        self.records.clear()
        self.messages.delete(*self.messages.get_children())
        for row in rows:
            item = self.messages.insert("", "end", values=(row[0], row[1], row[2].replace("\n", "  ")[:240]))
            self.records[item] = row
        suffix = f" · 跳过 {invalid} 条格式损坏的记录" if invalid else ""
        self.page_label.set(f"第 {self.page_number + 1}/{self.total_pages} 页 · 匹配 {total} 条" + suffix)
        self.prev_button.state(["disabled"] if self.page_number == 0 else ["!disabled"])
        self.next_button.state(["disabled"] if self.page_number + 1 >= self.total_pages else ["!disabled"])

    def view_result(self):
        self.result_to_view = self.last_result["friend_id"] if self.last_result else None
        self.refresh_contacts()
        self.show("联系人与记录")

    def text_window(self, title, text):
        window = tk.Toplevel(self)
        window.title(title)
        window.geometry("760x560")
        body = ScrolledText(window, wrap="word", padx=20, pady=20, font=("Microsoft YaHei UI", 11))
        body.pack(fill="both", expand=True)
        body.insert("1.0", text)
        body.configure(state="disabled")
        self.input_bridge.install(window)

    def view_message(self, _event=None):
        selected = self.messages.selection()
        if selected and selected[0] in self.records:
            row = self.records[selected[0]]
            self.text_window("消息详情", f"{row[0]}  ·  {row[1]}\n\n{row[2]}")

    def view_profile(self):
        if not self.current_contact:
            return
        path = self.root_dir / "storage/profiles" / f"{self.current_contact['id']}.json"
        try:
            profile = read_json(path)
            if not profile:
                messagebox.showinfo("暂无画像", "尚未生成这个联系人的画像。", parent=self)
                return
            if profile.get("model_version") == 2:
                from memory.person_model import render_model
                self.text_window(self.current_contact["name"] + " · 人物与关系模型", render_model(profile))
                return
            labels = {"name": "姓名", "relationship": "关系", "relationship_notes": "关系备注",
                      "background": "背景", "current_status": "当前状态", "recent_summary": "近期动态",
                      "summary": "整体印象", "interests": "兴趣", "personality": "性格",
                      "communication_style": "说话风格", "common_topics": "常聊话题", "key_facts": "相关信息",
                      "dislikes": "不喜欢的事", "how_to_talk": "聊天建议", "voice_samples": "原话样例"}
            parts = []
            for key, label in labels.items():
                value = profile.get(key)
                if value:
                    content = "\n".join("• " + str(item) for item in value) if isinstance(value, list) else str(value)
                    parts.append(label + "\n" + content)
            self.text_window(self.current_contact["name"] + " · 已有画像", "\n\n".join(parts) or "画像暂时没有可显示的内容。")
        except (OSError, ValueError) as exc:
            messagebox.showerror("读取失败", str(exc), parent=self)

    def choose_account(self):
        value = filedialog.askdirectory(title="选择含有 Msg 子目录的微信账号目录", parent=self)
        if value:
            self.account.set(value)

    def save_local(self):
        try:
            save_preferences({"account_dir": self.account.get(), "interval": self.interval.get()}, self.root_dir)
            self.status.set("本机设置已保存")
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法保存", str(exc), parent=self)

    def save_model_settings(self):
        try:
            save_models(self.root_dir / ".env", {key: value.get() for key, value in self.model_vars.items()})
            for key, value in self.model_vars.items():
                if key.endswith("API_KEY"):
                    value.set("")
            self.status.set("模型配置已保存 · 下次启动任务生效")
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法保存", str(exc), parent=self)

    def open_path(self, path):
        try:
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(str(path))
        except OSError as exc:
            messagebox.showerror("无法打开目录", str(exc), parent=self)

    def destroy(self):
        if getattr(self, 'draft_tasks', None) and self.draft_tasks.busy:
            self.draft_tasks.force_stop()
        super().destroy()

    def close(self):
        if self.tasks.busy:
            if messagebox.askyesno("停止并关闭", "当前任务仍在运行。停止任务后关闭窗口？", parent=self):
                self.closing = True
                self.stop()
        else:
            self.destroy()
