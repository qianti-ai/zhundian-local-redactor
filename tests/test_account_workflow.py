"""Synthetic scan regression for a previously missed 20-digit account."""
from pathlib import Path

from PIL import Image,ImageDraw,ImageFont

from local_redactor.engine import Engine,DETECTION_VERSION


def test_old_scan_account_upgrade_export_and_restore(tmp_path):
    account='11001234567890123456'
    root=Path(__file__).resolve().parents[1]
    source=tmp_path/'synthetic-account.png'
    page=Image.new('RGB',(1300,480),'white');draw=ImageDraw.Draw(page)
    font=ImageFont.truetype(str(root/'resources/fonts/NotoSansSC-Regular.ttf'),48)
    draw.text((50,55),'银行账号：'+account,font=font,fill='black')
    draw.text((50,165),'合同金额：300000元',font=font,fill='black')
    page.save(source)
    engine=Engine(tmp_path/'app',root/'resources')
    try:
        engine.create_project('虚构长账号回归','synthetic-password')
        engine.import_file(source)
        doc=engine._state()['documents'][0];ident=doc['id']
        assert any(account in s['text'] for s in doc['segments'])
        amount_segment=next(s for s in doc['segments'] if '300000' in s['text'])
        start=amount_segment['text'].index('300000')
        engine.update_review(ident,{'add':{'segment_id':amount_segment['id'],'start':start,'end':start+6,'kind':'amount'}})
        amount_finding=doc['findings'][0]
        engine.update_review(ident,{'finding_id':amount_finding['id'],'enabled':False})
        old_token=engine._state()['entities'][0]['token']
        # Persist a previously reviewed version that missed the account.
        doc.update(detection_version=2,needs_detection=False,confirmed=True)
        engine._save();project=engine.snapshot()['project']['path']
        updated=engine.open_project(project,'synthetic-password')['documents'][0]
        assert updated['needs_detection'] and not updated['confirmed'] and updated['candidate'] is None
        assert any('银行账号' in i['message'] for i in updated['issues'])
        assert not updated['findings'][0]['enabled'] and engine._state()['entities'][0]['token']==old_token
        engine.detect(ident)
        doc=engine._document(ident)
        matches=[f for f in doc['findings'] if f['enabled'] and f['kind']=='bank_account']
        assert [f['original'] for f in matches]==[account]
        assert doc['detection_version']==DETECTION_VERSION
        assert not next(f for f in doc['findings'] if f['id']==amount_finding['id'])['enabled']
        # Independent export gate also detects the raw account even if detection
        # had supplied no confirmed account finding (the former double miss).
        errors=engine._validate({**doc,'findings':[]},source,{'segments':[{'text':'银行账号：'+account}],'issues':[]})
        assert any(i['code']=='new_sensitive' for i in errors)
        engine.update_review(ident,{'confirm':True})
        candidate=engine.generate(ident)['documents'][0]['candidate']
        assert candidate['valid'],candidate['issues']
        assert account not in candidate['text'] and '300000' in candidate['text']
        result=engine.restore(candidate['path'])['restored']
        assert result['valid'],result['issues']
        assert account in result['text'] and '300000' in result['text']
    finally:
        engine.close()
