from pathlib import Path
import pytest
from openpyxl import Workbook, load_workbook
from local_redactor import engine as service
from local_redactor.engine import Engine
from local_redactor.errors import RedactorError

A='731462089512'
B='731462089513'

@pytest.fixture
def engine(tmp_path,monkeypatch):
    e=Engine(tmp_path/'vault')
    monkeypatch.setattr(e.runtime,'_verify',lambda *a: [])
    monkeypatch.setattr(e,'status',lambda:{'ready':True})
    monkeypatch.setattr(e.detector,'find',lambda *a: [])
    e.create_project('虚构台账','dummy-only')
    yield e
    e.close()

def analyze(e,root,rows,hidden=False):
    w=Workbook()
    sh=w.active
    for row in rows:sh.append(row)
    if hidden:
        sh.merge_cells("A1:B1")
        sh.row_dimensions[3].hidden=True
        sh.column_dimensions['B'].hidden=True
        sh.sheet_state='hidden'
        w.create_sheet('可见表')
    path=root/'test.xlsx'
    w.save(path)
    w.close()
    ident=e.import_file(path)['documents'][-1]['id']
    e.detect(ident)
    return e._document(ident)

def generate(e,d):
    e.update_review(d['id'],{'confirm':True})
    return e.generate(d['id'])['documents'][-1]['candidate']

@pytest.mark.parametrize('rows,cells',[
    ([['银行账号','金额'],[A,12800],[B,15800]], ['A2','A3']),
    ([['银行账号'],[A],[B]],['A2','A3']),
    ([['名称','收款账号','金额'],['样例一',int(A),1000],['样例二',int(B),2000]],['B2','B3']),
    ([['账号','金额'],['7300599123400123456',5000]],['A2']),
    ([['银行账号：'+A,'样例']],['A1']),
    ([['银行账号',A],['收款账号',B]],['B1','B2']),
    ([['账号','订单号'],['０００１ ２３４５-６７８９','321432987654'],['金额','日期'],[999999,'2025-03-09']],['A2']),
])
def test_two_artifacts_and_restore(engine,tmp_path,rows,cells):
    d=analyze(engine,tmp_path,rows)
    found={f['segment_id'].split(':')[-1]:f['original'] for f in d['findings'] if f['kind']=='bank_account'}
    assert set(found)==set(cells)
    candidate=generate(engine,d)
    assert candidate['valid'],candidate['issues']
    out=Path(engine.export(d['id'],tmp_path/'public')['exported_path'])
    wb=load_workbook(out)
    for pos in cells:
        assert '〔账户_' in wb.active[pos].value
        assert found[pos] not in out.with_suffix('.ai.txt').read_text(encoding='utf8')
    wb.close()
    result=engine.restore(out)['restored']
    assert result['valid']
    restored=load_workbook(result['path'])
    for pos in cells:assert found[pos] in str(restored.active[pos].value)
    restored.close()

def test_merged_hidden_and_column(engine,tmp_path):
    d=analyze(engine,tmp_path,[['收款账号',None,'金额'],['人民币','外币','元'],[A,B,890000],['账号','付款账号','日期'],['000002','000003',20260101]],True)
    assert [f['original'] for f in d['findings']]==[A,B,'000002','000003']
    for enabled in (False,True):
        engine.update_review(d['id'],{'account_column':{'sheet_index':0,'column':2,'enabled':enabled}})
        assert [i['enabled'] for i in d['findings']]==[True,enabled,True,enabled]
        assert generate(engine,d)['valid']

@pytest.mark.parametrize('failure',['detection','writer','ai_only','same_value'])
def test_fail_closed(engine,tmp_path,monkeypatch,failure):
    d=analyze(engine,tmp_path,[['银行账号','金额'],[A,1500],[A,8000]])
    if failure=='detection':
        d['findings'].clear()
    elif failure=='ai_only':
        write=Path.write_text
        def corrupt(self,txt,*args,**kwargs):
            if self.name.endswith('.ai.txt'):txt+='\n'+A
            return write(self,txt,*args,**kwargs)
        monkeypatch.setattr(Path,'write_text',corrupt)
    else:
        writer=engine._write
        if failure=='same_value':
            engine.update_review(d['id'],{'finding_id':d['findings'][0]['id'],'enabled':False})
        def corrupt(doc,edits,*args):
            if failure=='writer':edits=[]
            else:edits=[dict(edits[0],segment_id='sheet:0:cell:A2')]
            return writer(doc,edits,*args)
        monkeypatch.setattr(engine,'_write',corrupt)
    candidate=generate(engine,d)
    assert not candidate['valid']
    with pytest.raises(RedactorError):engine.export(d['id'],tmp_path/'public')
    assert not (tmp_path/'public').exists()
