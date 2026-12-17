"""Local history, old vault migration and transactional switching with fictional records."""
import json
from pathlib import Path
import secrets
import sys
import zipfile

import pytest

from local_redactor import history_crypto, history
from local_redactor.engine import Engine
from local_redactor.errors import RedactorError
from local_redactor.storage import Vault

PASSWORD = 'synthetic-tests-only'
TITLE = '虚构蓝杉租赁争议'


@pytest.fixture
def engine(tmp_path, monkeypatch):
    if sys.platform == 'darwin':
        # Native keychain persistence uses its own isolated account in test_history_crypto.
        monkeypatch.setattr(history_crypto, '_key', secrets.token_bytes(32))
    e = Engine(tmp_path/'local', tmp_path/'no-models')
    yield e
    e.close()


def rows(engine):
    return engine.list_projects()['items']


def test_migrate_after_authentication_only_and_remember_across_sessions(engine):
    assert engine.list_projects() == {'items': [], 'unavailable': False}
    project = engine.create_project(TITLE, PASSWORD)['project']
    engine.import_text('虚构材料内容')
    file = Path(project['path'])
    enc = file.read_bytes()
    label = engine.base/'history'/(project['id']+'.recent')
    label.unlink()  # legacy folder contains only the password-protected vault
    engine.close()
    old = rows(engine)[0]
    assert old['name'] == '' and old['count'] is None and old['code'] == project['id']
    assert old['last_used'] == file.stat().st_mtime
    with pytest.raises(RedactorError):
        engine.open_project(file, 'wrong-password')
    assert rows(engine) == [old] and not label.exists()
    engine.open_project(file, PASSWORD)
    assert file.read_bytes() == enc
    other = Engine(engine.base, engine.runtime.root)
    try:
        entry, = rows(other)
        assert entry['name'] == TITLE and entry['count'] == 1
        assert entry['path'] == str(file)
        assert entry['last_used'] >= old['last_used']
        assert entry['project_id'] == entry['code']
        assert not other.vault
        for value in [PASSWORD, TITLE, '虚构材料内容', '提问文本.txt', str(file)]:
            assert value.encode('utf8') not in label.read_bytes()
        raw = history_crypto.unprotect(label.read_bytes(), history._context(entry['code'], engine.vault.salt))
        assert set(json.loads(raw)) == {'name','project_id','count','last_used'}
    finally:
        other.close()


def test_wrong_password_does_not_disrupt_current_or_publish_failed_backup(engine, tmp_path):
    original = engine.create_project(TITLE, PASSWORD)['project']
    engine.import_text('虚构甲方')
    archive = tmp_path/'synthetic.zdbackup'
    engine.backup(archive)
    active = engine.create_project('另一个虚构事项', PASSWORD)['project']
    engine.import_text('这是另一份虚构内容')
    previous = rows(engine)
    state = engine.vault.data
    source = Path(state['documents'][0]['source_path'])
    for target in [original['path'], active['path'], archive]:
        with pytest.raises(RedactorError) as caught:
            engine.open_project(target, 'incorrect', remember=False)
        assert caught.value.code == 'unlock'
        assert engine.vault.data is state and source.is_file()
        assert rows(engine) == previous
        with pytest.raises(RedactorError) as locked:
            Vault(active['path'], PASSWORD)
        assert locked.value.code == 'locked'
    with zipfile.ZipFile(archive) as data:
        assert all(n.endswith(('.zdv','.blob')) for n in data.namelist())
    restored = engine.open_project(archive, PASSWORD)['project']
    assert not source.exists()
    assert restored['id'] == original['id'] and restored['path'] != original['path']
    copies = [r for r in rows(engine) if r['name'] == TITLE]
    assert len(copies) == 2 and copies[0]['code'] != copies[1]['code']
    assert copies[0]['path'] == restored['path']
    assert copies[0]['project_id'] == copies[1]['project_id'] == original['id']
    engine.import_text('测试追加')
    assert [r['count'] for r in rows(engine) if r['name'] == TITLE] == [2,1]


def test_hidden_choice_survives_worker_reopen_and_import(engine):
    project = engine.create_project(TITLE, PASSWORD, remember=False)['project']
    engine.import_text('第一份')
    assert rows(engine)[0]['name'] == '' and not rows(engine)[0]['remember']
    engine.open_project(project['path'], PASSWORD, remember=True)
    assert rows(engine)[0]['name'] == TITLE and rows(engine)[0]['count'] == 1
    engine.open_project(project['path'], PASSWORD, remember=False)
    engine.close()
    engine.open_project(project['path'], PASSWORD, remember=None)
    engine.import_text('第二份')
    entry, = rows(engine)
    assert entry['name'] == '' and entry['count'] is None and not entry['remember']
    assert not entry['project_id']
    assert len(engine.snapshot()['documents']) == 2


def test_damaged_label_and_other_account_are_safe_and_repairable(engine, monkeypatch):
    first = engine.create_project(TITLE, PASSWORD)['project']
    other = engine.create_project('虚构异名事项', PASSWORD)['project']
    storage = engine.base/'history'
    one, two = [storage/(p['id']+'.recent') for p in [first,other]]
    one.write_bytes(two.read_bytes())
    assert engine.list_projects()['unavailable']
    assert [r['name'] for r in rows(engine)] == ['虚构异名事项','']
    one.write_bytes(b'broken')
    result = engine.open_project(first['path'], PASSWORD)
    assert result['project']['name'] == TITLE and rows(engine)[0]['name'] == TITLE
    with monkeypatch.context() as m:
        def denied(*args):
            raise RuntimeError('synthetic failure')
        m.setattr(history_crypto, 'protect', denied)
        m.setattr(history_crypto, 'unprotect', denied)
        assert all(not item['name'] for item in rows(engine))
        assert engine.list_projects()['unavailable']
        state = engine.create_project('虚构保护失败', PASSWORD)
        assert state['project']['history_warning'] and len(rows(engine)) == 3
        assert not (storage/(state['project']['id']+'.recent')).exists()
    assert engine.open_project(state['project']['path'], PASSWORD)['project']['name'] == '虚构保护失败'


def test_folder_is_source_of_truth_and_listing_never_decrypts_materials(engine, monkeypatch):
    project = engine.create_project(TITLE, PASSWORD)['project']
    path = Path(project['path'])
    def fail(*a):
        pytest.fail('history must not open a vault or materialize documents')
    monkeypatch.setattr(Vault, '_read', fail)
    monkeypatch.setattr(Vault, 'get_blob', fail)
    assert len(rows(engine)) == 1
    engine.close()
    path.rename(path.with_suffix('.old'))
    assert not rows(engine)


def test_incomplete_backup_has_no_history_or_conflict_with_current(engine, tmp_path):
    project = engine.create_project(TITLE, PASSWORD)['project']
    engine.import_text('测试材料')
    broken = tmp_path/'synthetic.zip'
    with zipfile.ZipFile(broken, 'w') as z:
        z.write(project['path'], 'project.zdv')
    with pytest.raises(OSError):
        engine.open_project(broken, PASSWORD)
    assert len(rows(engine)) == 1
    assert Path(engine.vault.data['documents'][0]['source_path']).is_file()
    assert len(list((engine.base/'projects').iterdir())) == 1
