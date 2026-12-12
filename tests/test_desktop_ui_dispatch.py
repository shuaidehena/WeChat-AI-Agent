"""Exercise the actual Tk form handlers against temporary files, without services."""
from pathlib import Path
import subprocess
import sys
import textwrap


def test_ui_forms_dispatch_and_save_without_real_data(tmp_path):
    script = textwrap.dedent('''
        import json, sys
        from pathlib import Path
        from desktop.app import DesktopApp
        from desktop import app as module
        root = Path(sys.argv[1])
        app = DesktopApp(root_dir=root)
        app.withdraw()
        app.update_idletasks()
        calls = []
        app.begin = lambda *args, **options: calls.append((args, options)) or True
        module.messagebox.showinfo = lambda *args, **kwargs: None
        module.messagebox.showerror = lambda *args, **kwargs: None
        module.messagebox.askyesno = lambda *args, **kwargs: False
        app.contact_input.set('测试联系人')
        app.extract()
        assert calls[-1][1]['name'] == '测试联系人'
        app.lookup_mode.set('微信内部 ID')
        app.contact_input.set('wxid_fixture')
        app.extract()
        assert calls[-1][1]['wxid'] == 'wxid_fixture' and 'name' not in calls[-1][1]
        app.extract(current=True)
        assert 'wxid' not in calls[-1][1] and 'name' not in calls[-1][1]
        app.current_contact = {'id':'fixture', 'name':'测试联系人'}
        app.generate_friend_profile()
        assert calls[-1][0][0] == 'friend_profile' and calls[-1][1]['friend_id']=='fixture'
        app.personal_use_llm.set(False)
        app.generate_personal_profile()
        assert calls[-1][0][0]=='personal_profile' and calls[-1][1]['use_llm'] is False
        app.interval.set('3')
        app.start_agent(False)
        assert calls[-1][1]['send'] is False and calls[-1][1]['interval']==3
        count=len(calls)
        app.start_agent(True)
        assert len(calls)==count, 'Cancelled send confirmation must not launch sender'
        app.identity_vars['name'].set('测试本人')
        app.identity_vars['current_status'].set('学生')
        app.identity_vars['hobbies'].set('阅读，音乐')
        assert app.save_my_identity()
        captured=[]
        app.text_window=lambda title,text: captured.append(text)
        app.view_used_profile()
        assert '测试本人' in captured[-1] and '学生' in captured[-1]
        app.save_local()
        assert json.loads((root/'storage/desktop_settings.json').read_text())['interval']==3
        app.model_vars['LLM_PROFILE_API_KEY'].set('fixture-secret')
        app.save_model_settings()
        assert 'LLM_PROFILE_API_KEY=fixture-secret' in (root/'.env').read_text()
        assert app.model_vars['LLM_PROFILE_API_KEY'].get()==''
        # Real event dispatch updates live counters and persists stage timings.
        from types import SimpleNamespace
        import time
        app.tasks.process=SimpleNamespace()
        app.tasks.release=lambda: setattr(app.tasks,'process',None)
        app.task_record={'time':'2026-11-10 00:00:00','task':'测试画像计时','status':'运行中'}
        app.task_history.append(app.task_record)
        app.task_started=time.monotonic()
        app.tasks.events.put(('event',{'kind':'stage','stage':'model','text':'等待模型','limit_seconds':30}))
        app.poll()
        assert '最多 30 秒' in app.task_progress_text.get()
        app.tasks.events.put(('event',{'kind':'stage_done','stage':'model','text':'等待模型','seconds':0.25}))
        app.tasks.events.put(('event',{'kind':'stage','stage':'save','text':'保存画像','limit_seconds':None}))
        app.tasks.events.put(('event',{'kind':'stage_done','stage':'save','text':'保存画像','seconds':0.01}))
        app.tasks.events.put(('exit',0))
        app.poll()
        assert app.task_record['status']=='成功' and 'seconds' in app.task_record
        assert len(app.task_record['stages'])==2
        saved=json.loads((root/'storage/desktop_tasks.json').read_text(encoding='utf-8'))
        assert saved[-1]['stages'][0]['seconds']==0.25
        app.tasks.events.put(('event',{'kind':'reply_preview','reply':'推荐消息','alternative':'备选消息','clarification':'','status':'generated'}))
        app.poll()
        assert '推荐消息' in app.reply_preview.get('1.0','end') and '备选消息' in app.reply_preview.get('1.0','end')
        app.tasks.events.put(('event',{'kind':'reply_preview','reply':'','alternative':'','clarification':'你指哪一天？','status':'needs_context'}))
        app.poll()
        assert '需要你确认' in app.reply_preview.get('1.0','end')
        # Two contacts stay separate across previews, clarification and reopening.
        from tkinter import ttk
        app.add_inbox({"friend_id":"b","friend_name":"乙","incoming":"消息乙","status":"generated","reply":"你好乙"})
        app.add_inbox({"friend_id":"a","friend_name":"甲","incoming":"哪天","status":"needs_context",
                       "clarification":"你周几有空","goal":"约时间","recent_history":[{"sender":"me","text":"下周"}]})
        app.open_inbox()
        def walk(parent):
            for child in parent.winfo_children():
                yield child
                yield from walk(child)
        controls = list(walk(app.inbox_window))
        inbox_tree = next(w for w in controls if isinstance(w, ttk.Treeview))
        buttons = {w.cget("text"):w for w in controls if isinstance(w, ttk.Button)}
        inbox_tree.selection_set(app.inbox[-1]["id"])
        draft_calls = []
        def fake_draft(request, callback):
            draft_calls.append(request)
            callback({"草稿":{"reply":"周六吧","alternative":"","clarification":"","needs_context":False}})
        app.start_draft = fake_draft
        app.ask_note = lambda *args, **kwargs: "周六有空"
        buttons["补充并重新起草"].invoke()
        assert draft_calls[-1]["friend_id"] == "a" and draft_calls[-1]["history"][0]["text"] == "下周"
        assert "约时间" in draft_calls[-1]["goal"] and "周六有空" in draft_calls[-1]["goal"]
        buttons["标为已处理"].invoke()
        stored=json.loads((root/"storage/reply_inbox.json").read_text(encoding="utf-8"))
        assert stored[-1]["reply"] == "周六吧" and stored[-1]["handled"]
        assert stored[-2]["reply"] == "你好乙" and not stored[-2]["handled"]
        app.current_contact = {"id":"b", "name":"乙"}
        app.try_reply()
        assert draft_calls[-1]["operation"] == "try_draft" and app.inbox[-1]["friend_id"] == "b"
        app.inbox_window.destroy()
        app.open_inbox()
        assert len(next(w for w in walk(app.inbox_window) if isinstance(w,ttk.Treeview)).get_children()) == 3
        assert set(app.pages)=={'聊天提取','联系人与记录','我的画像','AI 助手','设置','任务记录'}
        app.destroy()
        print('UI form dispatch, save, prompt preview, and send-confirmation checks passed')
    ''')
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)],
                            cwd=Path(__file__).resolve().parents[1],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "checks passed" in result.stdout
