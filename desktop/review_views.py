from datetime import datetime
from pathlib import Path
import queue
import uuid
import tkinter as tk
from tkinter import ttk, simpledialog, messagebox
from tkinter.scrolledtext import ScrolledText

from desktop.drafts import history_rows
from memory.profile_reviews import claims_in, load_reviews, save_review
from utils.atomic_io import write_json_atomic


class ReviewViews:
    def ask_note(self, title, prompt, parent):
        class NoteDialog(simpledialog.Dialog):
            def body(dialog, master):
                ttk.Label(master, text=prompt, wraplength=420).pack(anchor="w")
                dialog.field = tk.Text(master, width=56, height=4, wrap="word")
                dialog.field.pack(fill="both", expand=True)
                self.input_bridge.install(master)
                return dialog.field

            def apply(dialog):
                dialog.result = dialog.field.get("1.0", "end-1c").strip()

        return NoteDialog(parent, title).result

    def add_inbox(self, event):
        if not event.get("friend_id"):
            return
        item = {**event, "id": uuid.uuid4().hex, "time": datetime.now().isoformat(timespec="seconds"),
                "handled": event.get("status") == "sent"}
        self.inbox.append(item)
        self.persist_inbox()

    def persist_inbox(self):
        try:
            write_json_atomic(str(self.root_dir / "storage/reply_inbox.json"), self.inbox)
        except OSError as exc:
            self.status.set("待处理列表保存失败：" + str(exc))
        if getattr(self, "inbox_window", None) and self.inbox_window.winfo_exists():
            self.inbox_refresh()

    def try_reply(self):
        if not self.current_contact:
            return
        contact = self.current_contact.copy()
        incoming = self.ask_note("试写回复", "输入" + contact["name"] + "发来的消息", parent=self)
        if not incoming or not incoming.strip():
            return
        def receive(drafts):
            suggestion = drafts["草稿"]
            self.add_inbox({"friend_id": contact["id"], "friend_name": contact["name"], "incoming": incoming,
                            **suggestion, "status": "needs_context" if suggestion["needs_context"] else "generated"})
            self.open_inbox()
        self.start_draft({"operation": "try_draft", "friend_id": contact["id"],
                          "friend_name": contact["name"], "incoming": incoming}, receive)

    def start_draft(self, request, callback):
        if self.draft_tasks.busy:
            messagebox.showinfo("起草中", "请等待当前草稿完成。", parent=self)
            return
        try:
            self.draft_tasks.start(**request)
        except OSError as exc:
            messagebox.showerror("起草失败", str(exc), parent=self)
            return
        self.draft_callback = callback
        self.draft_answered = False
        self.status.set("正在生成供你查看的草稿")

    def poll_drafts(self):
        while True:
            try:
                kind, value = self.draft_tasks.events.get_nowait()
            except queue.Empty:
                return
            if kind == "event" and value["kind"] == "draft_result":
                self.draft_answered = True
                self.draft_callback(value["drafts"])
                self.status.set("草稿已生成")
            elif kind == "event" and value["kind"] == "error":
                self.draft_answered = True
                self.status.set("起草失败")
                messagebox.showerror("起草失败", value["text"], parent=self)
            elif kind == "exit":
                self.draft_tasks.release()
                if not self.draft_answered:
                    self.status.set("起草中断，请重新起草")

    def open_inbox(self):
        if getattr(self, "inbox_window", None) and self.inbox_window.winfo_exists():
            self.inbox_window.lift()
            return
        win = self.inbox_window = tk.Toplevel(self)
        win.title("按联系人处理回复")
        win.geometry("900x590")
        selected_contact = tk.StringVar(value="全部联系人")
        combo = ttk.Combobox(win, textvariable=selected_contact, state="readonly")
        combo.pack(fill="x")
        table = ttk.Treeview(win, columns=("name","time","state","incoming"), show="headings", height=7)
        for col, label in zip(table["columns"], ("联系人","时间","状态","对方原话")):
            table.heading(col,text=label)
        table.pack(fill="both", expand=True)
        detail = ScrolledText(win, wrap="word", height=8)
        detail.pack(fill="both", expand=True)
        detail.configure(state="disabled")
        def item():
            return next((it for it in self.inbox if table.selection() == (it["id"],)), None)
        def show(event=None):
            it = item() or {}
            parts = [it.get("friend_name",""), "对方：" + it.get("incoming","")]
            for key, label in (("reply","推荐"),("alternative","备选"),("clarification","待补充"),("supplement","你的补充")):
                if it.get(key):
                    parts.append(label + "：" + it[key])
            detail.configure(state="normal")
            detail.delete("1.0","end")
            detail.insert("1.0","\n\n".join(parts))
            detail.configure(state="disabled")
            for key, button in copy_buttons.items():
                button.state(["!disabled"] if it.get(key) else ["disabled"])
        def refresh():
            old = table.selection()
            table.delete(*table.get_children())
            contacts = {it["friend_name"]+" · "+it["friend_id"]:it["friend_id"] for it in self.inbox}
            combo.configure(values=["全部联系人",*sorted(contacts)])
            for it in reversed(self.inbox):
                if contacts.get(selected_contact.get(),it["friend_id"]) != it["friend_id"]:
                    continue
                state = {"blocked": "已拦截", "failed": "发送失败", "sent": "已发送",
                         "needs_context": "待补充", "generated": "待处理"}.get(it.get("status"), "待处理")
                if it["handled"] and state != "已发送":
                    state = "已处理"
                table.insert("", "end", iid=it["id"], values=(it["friend_name"],it["time"],state,it["incoming"][:90]))
            keys = table.get_children()
            if keys:
                table.selection_set(old[0] if old and old[0] in keys else keys[0])
            show()
        def retry():
            it = item()
            if not it:
                return
            note = self.ask_note("补充上下文", it.get("clarification") or "补充说明或希望怎样改写", parent=win)
            if not note:
                return
            def receive(drafts):
                suggestion = drafts["草稿"]
                it.update(suggestion, supplement="\n".join(filter(None, [it.get("supplement"), note])), handled=False, status="needs_context" if suggestion["needs_context"] else "generated")
                self.persist_inbox()
            self.start_draft({"operation":"retry_draft", "friend_id":it["friend_id"], "friend_name":it["friend_name"],
                              "incoming":it["incoming"], "history":it.get("recent_history",[]),
                              "goal":"\n".join(filter(None,[it.get("goal"),it.get("supplement"),note]))}, receive)
        def done():
            it = item()
            if it:
                it["handled"] = True
                self.persist_inbox()
        def copy(key):
            text = (item() or {}).get(key)
            if text:
                self.clipboard_clear()
                self.clipboard_append(text)
                self.status.set("回复已复制")
        self.inbox_refresh = refresh
        combo.bind("<<ComboboxSelected>>", lambda _:refresh())
        table.bind("<<TreeviewSelect>>", show)
        row=ttk.Frame(win)
        row.pack(fill="x")
        copy_buttons = {key: self.button(row, label, lambda key=key: copy(key))
                        for key, label in (("reply", "复制推荐"), ("alternative", "复制备选"))}
        self.button(row,"补充并重新起草",retry)
        self.button(row,"标为已处理",done)
        self.input_bridge.install(win)
        refresh()

    def evidence_review(self):
        contact = self.current_contact
        if not contact:
            return
        path = self.root_dir/"storage/profiles"/(contact["id"]+".json")
        from desktop.data import read_json
        profile = read_json(path,{})
        claims = list(claims_in({k:v for k,v in profile.items() if k not in ("uncertainty","evidence")}))
        if not claims:
            messagebox.showinfo("证据与纠正","请先生成带证据的好友画像。",parent=self)
            return
        reviews = load_reviews(path)
        evidence = {e["id"]:e for e in profile.get("evidence",[])}
        win = tk.Toplevel(self)
        win.title(contact["name"]+" · 证据与纠正")
        win.geometry("900x550")
        tree = ttk.Treeview(win,columns=("status",),height=12)
        tree.heading("#0",text="画像结论 / 原话")
        tree.heading("status",text="评价")
        tree.column("#0",width=650)
        tree.pack(fill="both",expand=True)
        entries = {}
        for claim in claims:
            statement = claim["statement"]
            node = tree.insert("","end",text=statement,values=(reviews.get(statement,{}).get("status","待核对"),))
            entries[node] = (node,statement,None)
            for ref in claim["evidence_ids"]:
                source = evidence.get(ref)
                if source:
                    child = tree.insert(node,"end",text=source["time"]+"  "+source["quote"])
                    entries[child] = (node,statement,source)
        def context(event=None):
            selected = tree.selection()
            if not selected:
                return
            node,statement,source = entries[selected[0]]
            if not source:
                tree.item(node,open=True)
                return
            try:
                rows = history_rows(Path(contact["path"]))
            except OSError as exc:
                messagebox.showerror("无法读取聊天记录", str(exc), parent=win)
                return
            for i,row in enumerate(rows):
                if row["source_id"]==source["source_id"] and row["time"]==source["time"] and source["quote"] in row["text"] and row["sender"]==source["sender"]:
                    self.text_window("原话上下文", "\n\n".join(("▶ " if j==i else "")+r["time"]+"  "+("我" if r["sender"] in ("me","我") else "对方")+"  "+r["text"] for j,r in enumerate(rows[max(0,i-3):i+4],max(0,i-3))))
                    return
            messagebox.showinfo("核对原话","当前历史中未找到与引用一致的消息。",parent=win)
        def record(status):
            if not tree.selection():
                return
            node,statement,_ = entries[tree.selection()[0]]
            note = self.ask_note(status,statement+"\n你的说明（可留空）",parent=win)
            if note is not None:
                save_review(path,statement,status,note)
                tree.item(node,values=(status,))
        tree.bind("<Double-1>",context)
        row=ttk.Frame(win)
        row.pack(fill="x")
        self.button(row,"查看原话",context)
        for status in ("认可","不准确","已过时"):
            self.button(row,status,lambda status=status:record(status))

    def compare_message(self):
        selected=self.messages.selection()
        if not selected or not self.current_contact:
            messagebox.showinfo("历史对比","先选择对方发来的一条历史消息。",parent=self)
            return
        when,who,text=self.records[selected[0]]
        if who!="对方":
            messagebox.showinfo("历史对比","请选择对方的消息。",parent=self)
            return
        contact=self.current_contact.copy()
        def receive(drafts):
            win=tk.Toplevel(self)
            win.title(contact["name"]+" · 历史回复对比")
            body=ScrolledText(win,wrap="word",height=16,width=70)
            body.pack(fill="both",expand=True)
            body.insert("end","对方："+text+"\n\n")
            actual = drafts.pop("actual", "")
            for version,draft in drafts.items():
                body.insert("end",version+"："+(draft["reply"] or draft["clarification"])+"\n\n")
            body.configure(state="disabled")
            self.input_bridge.install(win)
            self.button(win,"查看当时我的回复",lambda:self.text_window("其后第一条本人消息",actual or "未找到后续本人消息"))
        self.start_draft({"operation":"replay_draft","friend_id":contact["id"],"friend_name":contact["name"],"chosen": (when, text)},receive)
