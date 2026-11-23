"""Occurrence-scoped exclusions and display-only review preparation."""
import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_redactor.engine import Engine
from local_redactor.errors import RedactorError
from local_redactor.mapping import entity_for
from local_redactor.worker import METHODS


def make_engine():
    state={'id':'a'*32,'revision':1,'counter':0,'entities':[],'documents':[]}
    entity=entity_for(state,'张三','person')
    split=entity_for(state,'张三','person',force=True)
    alias=entity_for(state,'小张','person')
    entity['group_id']=alias['group_id']=entity['id']
    for ident in ('first','second','unrelated'):
        findings=[] if ident=='unrelated' else [
            {'id':ident+'-1','entity_id':entity['id'],'enabled':True},
            {'id':ident+'-2','entity_id':entity['id'],'enabled':True},
            {'id':ident+'-split','entity_id':split['id'],'enabled':True},
            {'id':ident+'-alias','entity_id':alias['id'],'enabled':True}]
        state['documents'].append({'id':ident,'findings':findings,'revision':7,
                                  'confirmed':True,'candidate':{'valid':True},'status':'ready'})
    engine=Engine.__new__(Engine)
    engine.vault=SimpleNamespace(data=state,save=lambda:None)
    engine.snapshot=lambda:copy.deepcopy(state)
    return engine,state,entity


@pytest.mark.parametrize('scope,expected',[('document',[False,True,True]),('project',[False,False,True])])
def test_scope_invalidation_does_not_merge_split_names_or_aliases(scope,expected):
    engine,state,entity=make_engine()
    tokens=copy.deepcopy(state['entities'])
    engine.update_review('first',{'entity_toggle':{'entity_id':entity['id'],'scope':scope,'enabled':False}})
    assert [d['confirmed'] for d in state['documents']]==expected
    for doc in state['documents'][:2]:
        if not doc['confirmed']:
            assert doc['candidate'] is None and doc['revision']==8
            assert [f['enabled'] for f in doc['findings']]==[False,False,True,True]
    assert state['entities']==tokens
    engine.update_review('first',{'entity_toggle':{'entity_id':entity['id'],'scope':scope,'enabled':True}})
    assert all(f['enabled'] for d in state['documents'] for f in d['findings'])


@pytest.mark.parametrize('updates',[
    {'finding_ids':['first-1','missing'],'enabled':False},
    {'finding_ids':['first-1','second-1'],'enabled':False},
    {'finding_ids':[],'enabled':False},
    {'finding_ids':['first-1'],'enabled':'false'},
    {'entity_toggle':{'entity_id':'missing','scope':'project','enabled':False}},
    {'entity_toggle':{'entity_id':'placeholder','scope':'all','enabled':False}},
    {'entity_toggle':{'entity_id':'placeholder','scope':'project','enabled':None}},
    {'finding_ids':['first-1'],'enabled':False,'confirm':True},
])
def test_invalid_requests_are_atomic(updates):
    engine,state,entity=make_engine()
    if updates.get('entity_toggle',{}).get('entity_id')=='placeholder':
        updates=copy.deepcopy(updates);updates['entity_toggle']['entity_id']=entity['id']
    before=copy.deepcopy(state)
    with pytest.raises(RedactorError):engine.update_review('first',updates)
    assert state==before


def test_selected_occurrences_invalidate_only_their_document():
    engine,state,_=make_engine()
    engine.update_review('first',{'finding_ids':['first-1','first-1'],'enabled':False})
    assert [f['enabled'] for f in state['documents'][0]['findings']]==[False,True,True,True]
    assert state['documents'][0]['revision']==8
    assert state['documents'][1]['confirmed']


def test_failed_page_preparation_clears_stale_display_anchors(tmp_path):
    engine,state,_=make_engine();doc=state['documents'][0]
    doc.update(kind='docx',source_path=str(tmp_path/'source.docx'),metadata={},
               segments=[{'id':'a','text':'张三','location':{'preview_characters':[[0,1,1,2,2],None]}}])
    engine.workspace=SimpleNamespace(path=tmp_path)
    def fail(*args):raise RuntimeError('synthetic conversion failure')
    engine.runtime=SimpleNamespace(convert_office=fail)
    engine.prepare_review('first')
    assert doc['metadata']['preview_location_status']=='unavailable'
    assert 'preview_characters' not in doc['segments'][0]['location']
    assert doc['confirmed'] and doc['candidate']=={'valid':True} and doc['revision']==7


def test_excluded_occurrence_is_retained_in_real_export_and_reopen(tmp_path):
    resources=Path(__file__).resolve().parents[1]/'resources'
    engine=Engine(tmp_path/'app',resources)
    try:
        engine.create_project('虚构联动复核','test-password')
        engine.import_text('张三提交材料，张三核对材料。')
        doc=engine._state()['documents'][0];ident=doc['id']
        segment=next(s for s in doc['segments'] if s['id']!='filename')
        engine.update_review(ident,{'add_many':[
            {'segment_id':segment['id'],'start':0,'end':2,'kind':'person'},
            {'segment_id':segment['id'],'start':7,'end':9,'kind':'person'}]})
        doc['needs_detection']=False
        doc['detection_version']=2
        engine.update_review(ident,{'finding_ids':[doc['findings'][0]['id']],'enabled':False})
        engine.update_review(ident,{'confirm':True})
        result=engine.generate(ident)['documents'][0]['candidate']
        assert result['valid'],result['issues']
        token=engine._state()['entities'][0]['token']
        assert result['text']==f'张三提交材料，{token}核对材料。'
        project=engine.snapshot()['project']['path']
        reopened=engine.open_project(project,'test-password')['documents'][0]
        assert [f['enabled'] for f in reopened['findings']]==[False,True]
        assert engine._state()['entities'][0]['token']==token
    finally:engine.close()


def test_old_word_gets_anchors_without_mutating_review_or_candidate(tmp_path):
    from docx import Document
    from docx.shared import Pt
    resources=Path(__file__).resolve().parents[1]/'resources'
    source=tmp_path/'synthetic.docx'
    word=Document();word.styles['Normal'].font.name='Microsoft YaHei'
    word.styles['Normal'].font.size=Pt(14)
    word.add_paragraph('原告张三提交材料，被告张三核对记录。')
    word.save(source)
    engine=Engine(tmp_path/'app',resources)
    try:
        engine.create_project('虚构页面定位','test-password')
        engine.import_file(source)
        doc=engine._state()['documents'][0];ident=doc['id']
        assert doc['metadata']['preview_location_version']==1
        segment=next(s for s in doc['segments'] if '原告张三' in s['text'])
        assert any(segment['location']['preview_characters'])
        engine.update_review(ident,{'add':{'segment_id':segment['id'],'start':2,'end':4,'kind':'person'}})
        doc['needs_detection']=False;doc['confirmed']=True
        doc['candidate']={'valid':True,'revision':doc['revision']}
        doc['metadata'].pop('preview_location_version')
        for s in doc['segments']:s.get('location',{}).pop('preview_characters',None)
        before=copy.deepcopy({k:doc[k] for k in ('findings','confirmed','revision','candidate','needs_detection')})
        engine.prepare_review(ident)
        assert {k:doc[k] for k in before}==before
        assert any(segment['location']['preview_characters'])
        assert 'prepare_review' in METHODS
        blobs=[p['blob'] for p in doc['pages']]
        engine.prepare_review(ident)
        assert [p['blob'] for p in doc['pages']]==blobs
    finally:engine.close()
