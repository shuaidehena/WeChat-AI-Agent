import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from memory.person_model import empty_model, sample_history, build_model_prompt, validate_model


def valid_model(source="friend:1", text="我最近在准备考试", mode="person"):
    data = empty_model()
    data["my_global_style" if mode == "global_style" else "person_profile"] = {
        "summary":{"statement":"在准备考试", "judgment_type":"明确事实", "confidence":"高", "evidence_ids":["e1"]}}
    data["evidence"] = [{"id":"e1","source_id":source,"time":"2026-11-10T10:00:00+08:00",
                         "sender":"me" if mode == "global_style" else "friend", "quote":text}]
    return data


def test_reader_preserves_original_evidence_and_timestamps(tmp_path):
    from memory.friend_history_reader import FriendHistoryReader
    text="原话中  保留两个空格"
    path=tmp_path/'friend.jsonl'
    path.write_text(json.dumps({"time":"2026-11-10T10:00:00+08:00","sender":"friend","text":text},ensure_ascii=False),encoding='utf-8')
    collected=FriendHistoryReader('friend',str(tmp_path)).collect()
    row=collected['analysis_history'][0]
    assert row['text']==text and row['source_id']=='friend:1'
    assert row['time']=='2026-11-10T10:00:00+08:00'


def test_samples_cover_old_middle_recent_and_multiple_contacts():
    records=[{"friend_id":contact,"sender":"me","time":f"2026-11-10 {i:04}","text":str(i)*300,"source_id":f"{contact}:{i}"}
             for contact in ('a','b') for i in range(500)]
    selected,sources=sample_history(records)
    assert len(selected)<=240 and sum(len(row['text']) for row in selected)<=30000
    for contact in ('a','b'):
        indices=[int(row['source_id'].split(':')[1]) for row in selected if row['source_id'].startswith(contact+':')]
        assert 0 in indices and any(150<i<350 for i in indices) and 499 in indices
    assert all(row['source_id'] in sources for row in selected)


@pytest.mark.parametrize('change', ['quote','time','sender','source_id','reference','confidence'])
def test_fabricated_evidence_and_invalid_claims_rejected(change):
    data=valid_model()
    sources={'friend:1':{'text':'我最近在准备考试','time':'2026-11-10T10:00:00+08:00','sender':'friend'}}
    if change=='reference':data['person_profile']['summary']['evidence_ids']=['missing']
    elif change=='confidence':data['person_profile']['summary']['confidence']='确定无疑'
    else:data['evidence'][0][change]='invented'
    with pytest.raises(ValueError):validate_model(data,sources)


def test_schema_roundtrip_and_person_specific_style_in_reply():
    from memory.profile import FriendProfile
    from agent.prompt import PromptBuilder
    from personal.style_schema import PersonalStyle
    model=valid_model()
    model['my_style_with_person']={'special_address':'称呼测试甲'}
    model['relationship_profile']={'timeline':[{'time':'2026-11-10','event':'考试安排'}]}
    profile=FriendProfile.from_dict({'model_version':2,**model})
    assert profile.analysis==model and profile.to_dict()['relationship_profile']==model['relationship_profile']
    assert not profile.is_empty()
    prompt=PromptBuilder().build(message={'content':'那件事呢'},style_context={'profile_model':profile.analysis},
                                 personal_style=PersonalStyle(),conversation_goal='先确认时间')
    assert '称呼测试甲' in prompt and '考试安排' in prompt and '先确认时间' in prompt
    assert 'needs_context' in prompt and '不过度追问' in prompt
    assert '{{incoming_message}}' not in prompt and '{{relationship_profile}}' not in prompt
    assert '禁止客服腔：当然可以' not in prompt


def test_global_style_cannot_create_other_person_relationship():
    data=valid_model(source='me:1',mode='global_style')
    sources={'me:1':{'text':'我最近在准备考试','time':'2026-11-10T10:00:00+08:00','sender':'me'}}
    data['relationship_profile']={'relationship':'情侣'}
    with pytest.raises(ValueError):validate_model(data,sources,mode='global_style')


def test_unresolved_hypothesis_may_have_no_evidence_but_facts_cannot():
    data=valid_model()
    sources={'friend:1':{'text':'我最近在准备考试','time':'2026-11-10T10:00:00+08:00','sender':'friend'}}
    data['uncertainty']=[{'statement':'具体学校未知','judgment_type':'推测','confidence':'低','evidence_ids':[]}]
    assert validate_model(data,sources)['uncertainty']
    data['person_profile']['school']=data['uncertainty'][0]
    with pytest.raises(ValueError):validate_model(data,sources)


def test_unverified_boundary_is_not_promoted_to_fact():
    data=valid_model()
    sources={'friend:1':{'text':'我最近在准备考试','time':'2026-11-10T10:00:00+08:00','sender':'friend'}}
    data['boundaries']=[{'statement':'未经证实的边界','judgment_type':'明确事实','confidence':'高','evidence_ids':[]}]
    result=validate_model(data,sources)
    assert not result['boundaries'] and result['uncertainty'][0]['unverified_boundary']=='未经证实的边界'


def test_real_global_style_analysis_keeps_structured_result(monkeypatch):
    from personal.style_analyzer import StyleAnalyzer
    data=valid_model(source='me:1',mode='global_style')
    analyzer=StyleAnalyzer(use_llm=True)
    analyzer._get_llm=lambda:SimpleNamespace(config=SimpleNamespace(is_configured=lambda _:True),chat=lambda *a,**kw:json.dumps(data))
    messages=[{'sender':'me','text':'我最近在准备考试','time':'2026-11-10T10:00:00+08:00','source_id':'me:1'}]
    style=analyzer.analyze(messages,history_for_examples=messages)
    assert style.model_version==2 and style.my_global_style==data['my_global_style']
    assert style.evidence==data['evidence']


@pytest.mark.parametrize('raw', ['plain text','{}','{"reply":"x","alternative":"y","needs_context":"false","clarification":""}'])
def test_malformed_reply_requires_owner_confirmation(raw):
    from agent.reply_result import parse_reply
    result=parse_reply(raw)
    assert result['needs_context'] and result['reply']=='' and result['alternative']==''


@pytest.mark.parametrize('needs_context', [True,False])
def test_agent_only_sends_recommended_reply_never_questions_or_alternative(needs_context):
    from agent.agent import ChatAgent
    from agent.context import ConversationContext
    from agent.prompt import PromptBuilder
    from agent.reply_guard import ReplyGuard
    from personal.style_schema import PersonalStyle
    calls=[]
    agent=ChatAgent.__new__(ChatAgent)
    agent._cooldown_remaining=agent._cooldown_rounds=0
    agent.auto_send=True
    agent._friend_name='测试对象'
    agent._friend_info={}
    agent.profile=agent.style={}
    agent.decision=SimpleNamespace(should_reply=lambda _:True)
    agent.context=ConversationContext()
    agent.prompt_builder=PromptBuilder()
    agent.guard=ReplyGuard()
    agent.sender=SimpleNamespace(send=lambda text,**kwargs:calls.append(text) or True)
    agent.logger=SimpleNamespace(log_info=lambda *args:None,log_reply=lambda *args:None)
    agent._load_personal_style=lambda:PersonalStyle()
    agent._save_prompt_debug=lambda *args:None
    agent.llm=SimpleNamespace(chat=lambda *args,**kwargs:json.dumps({'reply':'推荐文本','alternative':'备选文本',
        'needs_context':needs_context,'clarification':'具体是哪一天？' if needs_context else ''},ensure_ascii=False))
    result=agent.process_message({'sender':'friend','content':'那天几点？'})
    if needs_context:
        assert calls==[] and result['status']=='needs_context' and result['reply']==''
    else:
        assert len(calls)==1 and calls[0].endswith('推荐文本') and '备选文本' not in calls[0]
        assert result['alternative']=='备选文本'


def test_global_style_and_evidence_persist_without_legacy_truncation(tmp_path):
    from personal.style_schema import PersonalStyle
    from personal.style_storage import StyleStorage
    path=tmp_path/'my_style.json'
    path.write_text('{"summary":"旧画像"}',encoding='utf-8')
    style=PersonalStyle(model_version=2,my_global_style={'summary':{'statement':'跨关系口语表达'}},
                        evidence=[{'quote':'只在本机查看的原话'}],uncertainty=['未确认其他场景'])
    assert StyleStorage(str(path)).save(style)
    loaded=StyleStorage(str(path)).load()
    assert loaded.my_global_style==style.my_global_style and loaded.evidence==style.evidence
    assert Path(str(path)+'.before-v2.json').is_file()
    assert '只在本机查看的原话' not in loaded.get_profile_text()
    assert '只在本机查看的原话' in loaded.get_profile_text(include_samples=True)
