"""Isolated UI verification: no WeChat access, real sends, model calls or npm.

Run: python desktop/web/tests/smoke.py
Requires the optional Python Playwright package and installed Microsoft Edge.
All /api requests are intercepted; screenshots contain synthetic test data only.
"""
from copy import deepcopy
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from urllib.parse import urlsplit, parse_qs
from playwright.sync_api import sync_playwright, expect

WEB = Path(__file__).resolve().parents[1]
ARTIFACTS = WEB / 'tests' / 'artifacts'
ARTIFACTS.mkdir(exist_ok=True)

class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def main():
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(QuietHandler, directory=str(WEB)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    agent = dict(running=False, state='STOPPED', auto_send=False, scan_cycles=128,
                 received=24, replied=18, avg_latency_ms=1238, goal={})
    models = {task: dict(provider='deepseek', model='deepseek-chat', has_key=True,
                        base_url='https://example.invalid/v1', temperature=.7, max_tokens=1024,
                        env_override=task == 'memory') for task in ('chat', 'memory', 'profile')}
    health = dict(wechat=dict(running=True, title='微信', calibration=dict(exists=True, size_matches=True)), models=models)
    contacts = [dict(id='alice', name='林知夏', count=2168, latest='2026-12-12 09:30', has_profile=True,
                     profile_version=2, history_delta=18, policy_mode='draft', pending_count=2, relation='好友', tags=['设计']),
                dict(id='bob', name='陈予安', count=936, latest='2026-12-11 20:00', has_profile=True,
                     profile_version=1, history_delta=0, policy_mode='auto', pending_count=0),
                dict(id='xss', name='<img src=x onerror="window.__xss=1">', count=0)]
    items = [dict(id='draft1', friend_id='alice', friend_name='林知夏', incoming='周末要不要一起去看那个新展？',
                  reply='好呀！周六下午怎么样？我们看完可以顺便喝杯咖啡。', alternative='听起来不错，展览在哪里呀？',
                  time='2026-12-12 09:30', status='pending', handled=False,
                  memories_used=['喜欢摄影和设计展'], knowledge_used=['周末安排'], model_used='deepseek-chat',
                  policy_action='draft', timings_ms=dict(prompt_ms=42, llm_ms=1170, send_ms=26)),
             dict(id='draft2', friend_id='bob', friend_name='陈予安', incoming='上次那个时间确定了吗？', reply='',
                  clarification='请确认具体的活动和时间。', needs_context=True, status='needs_context', time='2026-12-12 09:20')]
    policy = dict(default_mode='inherit', group_default_mode='draft', outgoing_prefix='[自动回复]:',
                  debounce_seconds=.8, quiet_hours=dict(enabled=True, start='23:00', end='07:00'), blacklist=['文件传输助手'])
    documents = [dict(filename='about_me.md', content='# 关于我\n喜欢摄影、徒步和城市里的小咖啡馆。')]
    knowledge_policy = dict(default_access='private', files={'about_me.md': dict(access='allowlist', sensitivity='normal', allowed_contacts=['alice'])})
    task = dict(id='t1', operation='friend_profile', status='completed', started_at='2026-12-12 09:20', seconds=3.5,
                stages=[dict(stage='history', text='读取聊天历史', seconds=.4), dict(stage='model', text='模型归纳', seconds=2.8), dict(stage='save', text='保存画像', seconds=.3)])
    calls, errors, trash = [], [], []
    profile_job = {}
    contacts[0].update(history_version="1-123", duplicates=[dict(id="bob", name="旧备注", count=936, latest="2026-12-10")])
    meta = dict(relation='好友',tags=['设计'],notes='周末常见面')
    def mock(route):
        request=route.request; parsed=urlsplit(request.url); path=parsed.path; query=parse_qs(parsed.query)
        body=request.post_data_json if request.post_data else {}; method=request.method
        calls.append((method,path,deepcopy(body)))
        result={}; status=200
        if path=='/api/bootstrap': result=dict(agent=agent,health=health,contacts_count=3,pending_inbox=2,tasks=[task],preferences=dict(interval=2),policy=policy)
        elif path=='/api/contacts': result=dict(contacts=contacts)
        elif path=='/api/history-trash': result=dict(items=trash)
        elif path=='/api/history-trash/fixture/restore':
            contacts.insert(0, trash.pop()['contact'])
            result=dict(ok=True)
        elif method=='DELETE' and path=='/api/contacts/alice/history':
            trash.append(dict(trash_id='fixture',friend_id='alice',display_name='林知夏',message_count=2168,contact=contacts.pop(0)))
            result=dict(ok=True)
        elif path=='/api/health': result=health
        elif path=='/api/tasks':
            current = [task, profile_job] if profile_job else [task]
            result=dict(tasks=current,active={'agent':None,'job':profile_job or None,'draft':None},logs=[dict(data=dict(text='本地服务已就绪',level='info'),ts='2026-12-12 09:20')])
        elif path=='/api/tasks/stop':
            if body.get('task_id')=='progress':
                profile_job.clear()
            result=dict(ok=True)
        elif path=='/api/agent/state': result=agent
        elif path=='/api/agent/start': agent.update(running=True,auto_send=body['send'],state='RUNNING'); result=dict(ok=True)
        elif path=='/api/agent/pause': agent.update(state='PAUSED'); result=dict(ok=True)
        elif path=='/api/agent/resume': agent.update(state='RUNNING'); result=dict(ok=True)
        elif path in ('/api/agent/stop','/api/agent/force-stop'): agent.update(running=False,auto_send=False,state='STOPPED');result=dict(ok=True)
        elif path=='/api/agent/goal': agent['goal']=dict(friend_id=body['friend_id'],text=body['goal'],once=body['once']);result=dict(ok=True)
        elif path=='/api/inbox':
            chosen=items
            if query.get('friend_id'): chosen=[i for i in chosen if i['friend_id']==query['friend_id'][0]]
            counts={s:sum(s=='all' or i.get('status')==s for i in chosen) for s in ('all','pending','needs_context','blocked','sent','handled')}
            if query.get('status',['all'])[0]!='all': chosen=[i for i in chosen if i['status']==query['status'][0]]
            result=dict(items=chosen,counts=counts)
        elif path.startswith('/api/inbox/'):
            item=next((i for i in items if i['id']==path.split('/')[3]),items[0])
            if method=='PATCH': item.update(body)
            elif path.endswith('/send'): item.update(reply=body['text'],status='sent',handled=True)
            elif path.endswith('/regenerate'): item.update(reply='重新生成的草稿',status='pending')
            result=dict(ok=True,item=item)
        elif path.endswith('/history'): result=dict(rows=[dict(time='2026-12-12 09:20',sender='我',text='周末见！'),dict(time='2026-12-12 09:19',sender='对方',text='好的，那就约好了。')],total=2,total_pages=1,page=0,invalid=0)
        elif path.endswith('/profile'):
            result=dict(exists=True,version=2,rendered='林知夏\n\n兴趣与偏好\n喜欢摄影，常在周末看设计展。\n\n沟通建议\n语气自然简短，适合分享日常生活。',updated_time='2026-12-11',claims=[dict(statement='喜欢摄影',evidence_ids=['e1'])],reviews={},evidence={'e1':dict(id='e1',source_id='s1',quote='最近开始学摄影了',time='2026-12-10',sender='对方')})
        elif path.endswith('/evidence/context'): result=dict(found=True,context=[dict(time='2026-12-10',sender='对方',text='最近开始学摄影了',highlight=True)])
        elif path.endswith('/evidence/review'):
            assert body['status'] in ('认可','不准确','已过时'); result=dict(ok=True)
        elif path.endswith('/memories'): result=dict(memories=[dict(id='m1',text='喜欢摄影',metadata=dict(type='兴趣',importance=.8),score=.92)],count=1)
        elif '/memories/' in path: result=dict(ok=True)
        elif path.endswith('/meta'):
            if method=='PUT': meta.update(body)
            result=meta
        elif path.startswith('/api/contacts/') and path.endswith('/policy'): result=dict(mode='draft',cooldown_seconds=10,notes='')
        elif path.endswith('/try-draft'): result=dict(ok=True,draft=dict(reply='当然好呀！',alternative='可以的',clarification=''),inbox_item=dict(id='draft1'))
        elif path.endswith('/replay'): result=dict(ok=True,drafts={'v1':dict(reply='好的'),'v2':dict(reply='周末见！')},actual=dict(text='周末见！'))
        elif path=='/api/personal': result=dict(identity=dict(name='小林',current_status='产品设计师',hobbies=['摄影','徒步']),style=dict(message_count=3240,sources=['alice','bob'],updated_time='2026-12-12'),style_text='自然、简洁，偶尔带一点轻松的幽默。\n常用表达：好呀、可以的、周末见。',prompt_preview='你是小林，一名产品设计师。',has_previous=True)
        elif path=='/api/knowledge': result=dict(documents=documents,policy=knowledge_policy,source_dir='storage/knowledge/sources')
        elif path=='/api/knowledge/document':
            if method=='POST':
                found=next((d for d in documents if d['filename']==body['filename']),None)
                if found: found.update(body)
                else: documents.append(body)
            result=dict(ok=True)
        elif path=='/api/knowledge/policy': knowledge_policy.update(body['policy']);result=dict(ok=True)
        elif path=='/api/knowledge/search': result=dict(results=[dict(source='about_me.md',text='喜欢摄影、徒步和咖啡。',score=.93)])
        elif path=='/api/settings': result=dict(local=dict(account_dir='',interval=2),models=models,policy=policy,providers=['deepseek','qwen'])
        elif path=='/api/health/test-llm': result=dict(ok=True,task=body['task'],model='deepseek-chat',latency_ms=248)
        elif method in ('POST','PUT','DELETE'): result=dict(ok=True)
        else: status=404;result=dict(error=f'Unexpected mocked endpoint: {method} {path}')
        route.fulfill(status=status,content_type='application/json',body=json.dumps(result,ensure_ascii=False))
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='msedge',headless=True)
        page=browser.new_page(viewport=dict(width=1440,height=1000),device_scale_factor=1)
        page.set_default_timeout(10000)
        page.on('pageerror',lambda error:(errors.append(str(error)),print('PAGE ERROR:', str(error), flush=True)))
        page.add_init_script("""window.__xss=0; window.EventSource=class {constructor(){window.__sse=this;this.listeners={};setTimeout(()=>this.onopen?.(),0)}addEventListener(k,fn){this.listeners[k]=fn}close(){} }; window.emit=e=>window.__sse.onmessage({data:JSON.stringify(e)});""")
        page.route('**/api/**',mock)
        def screenshot(name):
            while page.locator('#toasts button').count():
                page.locator('#toasts button').first.click()
            page.screenshot(path=str(ARTIFACTS/name),full_page=True)
        page.goto(f'http://127.0.0.1:{server.server_port}/')
        expect(page.locator('#metrics')).to_be_visible()
        screenshot('dashboard-light.png')
        page.locator('[data-action="theme"]').click()
        expect(page.locator('html')).to_have_attribute('data-theme','dark')
        page.reload();expect(page.locator('html')).to_have_attribute('data-theme','dark')
        expect(page.locator('#metrics')).to_be_visible();screenshot('dashboard-dark.png')
        page.locator('[data-action="theme"]').click()
        page.locator('[data-action="preview"]').click();expect(page.locator('[data-action="pause"]')).to_be_visible()
        page.evaluate("emit({type:'heartbeat',slot:'agent',data:{state:'RUNNING',running:true,scan_status:'warning',scan_text:'微信已最小化'}})")
        expect(page.locator('#pipeline-caption')).to_contain_text('微信已最小化')
        expect(page.locator('.status-pill')).to_contain_text('监听受阻')
        page.evaluate("emit({type:'heartbeat',slot:'agent',data:{scan_status:'ok',scan_text:'等待新消息',source:'微信控件',visible_count:5,unread_count:0,last_scan_at:1700000000}})")
        expect(page.locator('#pipeline-caption')).to_contain_text('可见 5 条')
        page.locator('[data-action="pause"]').click();expect(page.locator('[data-action="resume"]')).to_be_visible()
        page.locator('[data-action="resume"]').click();expect(page.locator('[data-action="force-stop"]')).to_be_visible()
        page.locator('[data-action="force-stop"]').click();expect(page.locator('[data-action="auto"]')).to_be_visible()
        page.locator('[data-action="auto"]').click();expect(page.locator('dialog')).to_be_visible()
        page.locator('dialog [data-action="cancel"]').click();assert not any(b.get('send') for m,u,b in calls if u=='/api/agent/start')
        page.keyboard.press('Control+k');page.locator('dialog input').fill('林知夏');page.keyboard.press('Enter')
        expect(page.locator('.timeline')).to_be_visible()
        page.locator('[data-action="replay"]').click();page.locator('dialog [data-action="run-replay"]').click();expect(page.locator('#replay-result')).to_contain_text('实际回复');page.keyboard.press('Escape')
        expect(page.locator('#contact-body')).to_contain_text('旧备注')
        page.locator('[data-action="delete-history"]').click()
        expect(page.locator('dialog')).to_contain_text('微信原始聊天')
        page.locator('dialog [data-action="cancel"]').click()
        assert not any(m=='DELETE' for m,u,b in calls)
        page.locator('[data-action="delete-history"]').click()
        page.locator('dialog [data-action="confirm"]').click()
        expect(page.locator('.contact-title')).to_contain_text('陈予安')
        assert any(m=='DELETE' and b=={'confirm_id':'alice','version':'1-123'} for m,u,b in calls)
        page.locator('[data-action="trash"]').click()
        page.locator('[data-action="restore-record"]').click()
        expect(page.locator('.contact-title')).to_contain_text('林知夏')
        page.locator('[data-tab="meta"]').click()
        expect(page.locator('[name="notes"]')).to_have_value('周末常见面')
        page.locator('[name="relation"]').fill('画室同学')
        page.locator('[name="tags"]').fill('设计， 水彩')
        page.locator('[name="notes"]').fill('一起画画\n 带画纸')
        page.locator('#friend-meta [type="submit"]').click()
        expect(page.locator('.contact-title')).to_contain_text('画室同学')
        assert meta==dict(relation='画室同学',tags=['设计','水彩'],notes=['一起画画','带画纸'])
        page.locator('[data-tab="profile"]').click();page.locator('.claim summary').click();page.locator('[data-action="context"]').click();expect(page.locator('dialog')).to_contain_text('最近开始学摄影了');page.keyboard.press('Escape')
        page.locator('[data-action="review"]').first.click();expect(page.locator('[data-review-status="0"]')).to_contain_text('认可')
        page.locator('[data-tab="memories"]').click();expect(page.locator('.memory-card')).to_contain_text('喜欢摄影')
        page.locator('[data-tab="policy"]').click();page.locator('#contact-policy [type="submit"]').click()
        page.locator('[data-tab="lab"]').click();page.locator('[name="incoming"]').fill('一起看展吗');page.locator('#draft-lab [type="submit"]').click();expect(page.locator('#lab-result')).to_contain_text('当然好呀')
        page.keyboard.press('Alt+2');expect(page.locator('#reply-text')).to_be_visible()
        page.locator('#reply-text').fill('编辑后的中文回复');page.evaluate("emit({type:'inbox_updated',data:{}})");page.wait_for_timeout(550);expect(page.locator('#reply-text')).to_have_value('编辑后的中文回复')
        page.locator('[data-action="send"]').click();expect(page.locator('dialog')).to_contain_text('编辑后的中文回复');page.locator('dialog [data-action="confirm"]').click()
        page.wait_for_timeout(200);assert any(u.endswith('/send') and b.get('text')=='编辑后的中文回复' for m,u,b in calls)
        page.locator('[data-action="regenerate"]').click();expect(page.locator('#reply-text')).to_have_value('重新生成的草稿');assert any(u.endswith('/regenerate') and b=={'note':''} for m,u,b in calls)
        screenshot('inbox.png')
        page.keyboard.press('Alt+4');page.locator('[name="value"]').fill('林知夏');page.locator('#extract-form [type="submit"]').click()
        page.evaluate("emit({type:'error',slot:'job',data:{text:'请核对联系人',candidates:[{display_name:'林知夏',wxid:'wxid_fixture'}]}})")
        expect(page.locator('#extract-result')).to_contain_text('请核对联系人')
        page.locator('[data-action="choose"]').click()
        page.wait_for_timeout(150)
        assert any(u=='/api/extract' and b=={'mode':'wxid','value':'wxid_fixture'} for m,u,b in calls)
        page.evaluate("emit({type:'stage',slot:'job',data:{stage:'decrypt',text:'解密数据库'}})");expect(page.locator('#extract-progress')).to_contain_text('解密数据库')
        page.evaluate("emit({type:'stage_done',slot:'job',data:{stage:'decrypt',text:'解密数据库',seconds:0.5}})");expect(page.locator('#extract-progress')).to_contain_text('0.50 s')
        page.locator('#extract-form [data-action="stop"]').click();assert any(u=='/api/tasks/stop' and b['slot']=='job' for m,u,b in calls)
        page.evaluate("emit({type:'extract_result',slot:'job',data:{friend_id:'alice',display_name:'林知夏',message_count:2168}})");expect(page.locator('#extract-result')).to_contain_text('2,168')
        page.keyboard.press('Alt+5');page.locator('[name="name"]').fill('测试身份');page.locator('#identity-form [type="submit"]').click();page.locator('[data-action="prompt"]').click();expect(page.locator('dialog')).to_contain_text('产品设计师');page.keyboard.press('Escape')
        expect(page.locator('#profile-body')).to_contain_text('常用表达')
        profile_job.update(id='progress',slot='job',operation='personal_profile',status='running',
                           started_at=page.evaluate("new Date().toISOString()"),stage_text='分析本人消息 2/5')
        with page.expect_response('**/api/tasks'):
            page.evaluate("""job => {
                emit({type:'task_updated',slot:'job',data:{task:{...job,stage_text:'准备分析'}}});
                emit({type:'stage',slot:'job',data:{stage:'model',text:job.stage_text}});
            }""", profile_job)
            expect(page.locator('[data-profile-progress]')).to_contain_text('分析本人消息 2/5')
        expect(page.locator('[data-profile-progress]')).to_contain_text('分析本人消息 2/5')
        page.locator('[data-action="stop-profile"]').click()
        expect(page.locator('[data-action="generate"]')).to_be_enabled()
        assert any(u=='/api/tasks/stop' and b.get('task_id')=='progress' for m,u,b in calls)
        page.keyboard.press('Alt+6');expect(page.locator('[name="content"]')).to_contain_text('喜欢摄影')
        page.locator('[name="sensitivity"]').select_option('sensitive');page.locator('#document-form [type="submit"]').click();page.wait_for_timeout(100)
        assert knowledge_policy['files']['about_me.md']['sensitivity']=='sensitive'
        original_content=documents[0].pop('content')
        page.reload();expect(page.locator('[name="content"]')).to_be_disabled()
        saves_before=sum(u=='/api/knowledge/document' for m,u,b in calls)
        page.locator('#document-form [type="submit"]').click();page.wait_for_timeout(200)
        assert sum(u=='/api/knowledge/document' for m,u,b in calls)==saves_before, 'Metadata-only document must not overwrite source'
        documents[0]['content']=original_content
        page.locator('#knowledge-query [name="query"]').fill('我的爱好');page.locator('#knowledge-query [name="friend_id"]').select_option('alice');page.locator('#knowledge-query button').click();expect(page.locator('#knowledge-results')).to_contain_text('0.930')
        page.keyboard.press('Alt+7');page.locator('[data-task="chat"]').click();expect(page.locator('#ping-chat')).to_contain_text('248 ms')
        page.locator('[data-tab="policy"]').click();page.locator('#blacklist-input').fill('测试黑名单');page.locator('[data-action="add-blacklist"]').click();page.locator('#global-policy [type="submit"]').click()
        page.locator('[data-tab="tasks"]').click();page.locator('.task-row').click();expect(page.locator('.waterfall')).to_contain_text('模型归纳')
        page.evaluate("emit({type:'log',data:{text:'<img src=x onerror=window.__xss=1>',level:'error'}})");expect(page.locator('#live-terminal')).to_contain_text('<img src=x');assert page.locator('#live-terminal img').count()==0
        screenshot('tasks.png')
        page.keyboard.press('Alt+3');page.locator('#contact-search').fill('<img');expect(page.locator('#contact-list')).to_contain_text('<img');assert page.locator('#contact-list img').count()==0;assert page.evaluate('window.__xss')==0
        for width in (390,768,1024,1440):
            page.set_viewport_size(dict(width=width,height=900));page.goto(f'http://127.0.0.1:{server.server_port}/#/dashboard');expect(page.locator('#metrics')).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), f'Horizontal overflow at {width}'
            if width==390: screenshot('dashboard-mobile.png')
        page.evaluate("emit({type:'heartbeat',data:{scan_cycles:999}})");expect(page.locator('#metrics')).to_contain_text('999')
        page.evaluate("emit({type:'pipeline_stage',data:{stage:'ocr',ms:43}})");expect(page.locator('#pipeline')).to_contain_text('43 ms')
        page.evaluate("window.__sse.onerror()");expect(page.locator('#connection')).to_be_visible();expect(page.locator('#connection')).to_be_hidden(timeout=5000)
        assert not errors, errors
        report=dict(ok=True,javascript_errors=errors,intercepted_requests=len(calls),view_count=7,viewport_widths=[390,768,1024,1440],real_wechat_actions=0)
        (ARTIFACTS/'report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
        print(json.dumps(report))
        browser.close()
    server.shutdown()


if __name__=='__main__':
    main()
