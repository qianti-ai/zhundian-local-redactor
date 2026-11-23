import json
from pathlib import Path
import pytest
from local_redactor.errors import RedactorError
from local_redactor.storage import Vault, Workspace
from local_redactor.mapping import entity_for, restore_text
from local_redactor.textops import apply_edits


def test_unique_numbers_and_single_pass_restore():
    state={'id':'f23ab5619de94d09a7fc779f713a1fdc','entities':[]}
    a=entity_for(state,'13812345678','phone'); b=entity_for(state,'13899995678','phone')
    assert a['token']!=b['token']
    restored,edits,issues=restore_text(a['token']+' '+b['token'],state['entities'])
    assert restored=='13812345678 13899995678' and len(edits)==2 and not issues
    state['entities'][0]['original']=b['token']
    assert restore_text(a['token'],state['entities'])[0]==b['token']


def test_same_name_split_variants_and_foreign_tokens():
    state={'id':'a'*32,'entities':[]}
    a=entity_for(state,'张三','person'); assert entity_for(state,'张三','person') is a
    b=entity_for(state,'张三','person',force=True); assert a['token']!=b['token']
    assert restore_text('〔人物_bbbbbbbbbbbb_0001〕',state['entities'])[2]
    assert restore_text(a['token'].replace('〔','[').replace('〕',']'),state['entities'])[2]
    assert not restore_text('摘要没有提及主体。',state['entities'])[2]


@pytest.mark.parametrize('mutation',[lambda t:'〔'+t+'〕',lambda t:t[1:],lambda t:t[:-1],lambda t:t.replace('_',' '),lambda t:t.replace('人物','地区')])
def test_malformed_tokens_block_without_partial_restore(mutation):
    state={'id':'a'*32,'entities':[]}; entity=entity_for(state,'张三','person')
    text=mutation(entity['token'])+' '+entity['token']
    result,edits,issues=restore_text(text,state['entities'])
    assert issues and not edits and result==text


def test_numeric_id_has_one_nonoverlapping_finding(tmp_path):
    from local_redactor.detection import Detector
    findings=Detector(tmp_path).find_many([{'id':'cell','text':'110101199001012352'}])['cell']
    assert len(findings)==1 and findings[0]['kind']=='id_card'


def test_blob_replace_failure_preserves_previous_value(tmp_path,monkeypatch):
    import local_redactor.storage as storage
    vault=Vault(tmp_path/'vault','test-password',initial={'id':'test'})
    vault.put_blob('abc','first'.encode())
    def interrupted(*args): raise OSError('simulated interrupted commit')
    monkeypatch.setattr(storage.os,'replace',interrupted)
    with pytest.raises(OSError): vault.put_blob('abc','second'.encode())
    assert vault.get_blob('abc')==b'first'
    vault.close()


def test_final_number_scan_is_independent_and_exemption_is_not_global():
    from local_redactor.engine import Engine
    engine=Engine.__new__(Engine);engine._state=lambda:{'entities':[]}
    analysis={'segments':[{'text':'13812345678 13812345678'}],'issues':[]}
    # No detector result is needed for the final output checker to block a number.
    assert engine._validate({'kind':'text','findings':[]},None,analysis)
    original={'kind':'text','findings':[{'original':'13812345678','enabled':False,'segment_id':'a'},
                                       {'original':'13812345678','enabled':True,'segment_id':'b'}]}
    assert engine._validate(original,None,analysis)
    analysis['segments'][0]['text']='13812345678'
    assert not engine._validate(original,None,analysis)


def test_restore_refuses_known_sync_destination(tmp_path,monkeypatch):
    from local_redactor.storage import local_restore_destination
    monkeypatch.setenv('OneDrive',str(tmp_path/'sync'))
    with pytest.raises(RedactorError): local_restore_destination(tmp_path/'sync'/'restored')
    assert local_restore_destination(tmp_path/'local')==tmp_path/'local'


def test_offsets_do_not_cascade_or_overlap():
    assert apply_edits('张三和李四',[{'start':0,'end':2,'replacement':'李四'},{'start':3,'end':5,'replacement':'甲'}])=='李四和甲'
    with pytest.raises(RedactorError): apply_edits('张三李四',[{'start':0,'end':3,'replacement':'A'},{'start':2,'end':4,'replacement':'B'}])


def test_encrypted_project_blob_wrong_password_and_lock(tmp_path):
    target=tmp_path/'project'; state={'id':'abc','name':'秘密当事人','documents':[]}
    vault=Vault(target,'test-password',initial=state)
    vault.put_blob('abc123','张三的原件'.encode())
    assert '秘密当事人'.encode() not in (target/'project.zdv').read_bytes()
    assert '张三'.encode() not in (target/'abc123.blob').read_bytes()
    with pytest.raises(RedactorError): Vault(target,'test-password')
    vault.close()
    with pytest.raises(RedactorError): Vault(target,'wrong-password')
    vault=Vault(target,'test-password'); assert vault.data==state
    assert vault.get_blob('abc123').decode()=='张三的原件'
    raw=bytearray((target/'abc123.blob').read_bytes()); raw[-1]^=1; (target/'abc123.blob').write_bytes(raw)
    with pytest.raises(Exception): vault.get_blob('abc123')
    vault.close()


def test_workspace_cleanup_preserves_live_session(tmp_path):
    a=Workspace(tmp_path); (a.path/'secret').write_text('synthetic')
    b=Workspace(tmp_path); assert a.path.exists()
    a.close(); assert not a.path.exists(); b.close()
