"""HaS is opt-in. A model can never silently shorten, replace or remove a reviewed selection."""
from copy import deepcopy

import pytest

from local_redactor.engine import Engine
from local_redactor.errors import RedactorError
from local_redactor.mapping import restore_text


@pytest.fixture
def engine(tmp_path, monkeypatch):
    e = Engine(tmp_path / 'vault')
    monkeypatch.setattr(e.runtime, '_verify', lambda *a: [])
    monkeypatch.setattr(e.runtime, 'status', lambda: {'ready': True})
    e.create_project('测试', 'synthetic_password', remember=False)
    yield e
    e.close()


def scan(engine, monkeypatch, text, initial, proposals):
    doc_id = engine.import_text(text)['documents'][-1]['id']
    raw = [dict(start=text.index(name), end=text.index(name) + len(name), original=name,
                kind='organization', confidence=.8) for name in initial]
    monkeypatch.setattr(engine.detector, 'find_many', lambda segments, _policy: {
        s['id']: deepcopy(raw) if s['id'] == 'text:0' else [] for s in segments})
    monkeypatch.setattr(engine.has, '_load', lambda: None)
    monkeypatch.setattr(engine.has, '_infer', lambda _: {'组织': proposals})
    engine.detect(doc_id)
    doc = engine._document(doc_id)
    assert 'enhancement' not in doc
    before = deepcopy(engine._state()['entities'])
    engine.enhance(doc_id)
    assert doc['enhancement']['status'] == 'complete'
    assert before == engine._state()['entities']
    return doc, [r for r in doc['risks'] if r['source'] == 'has']


def choose(engine, doc, item, action='mask', **extra):
    engine.update_review(doc['id'], {'risk_decision': dict(ids=[item['id']], decision=action, **extra)})


def enabled(doc):
    return [f['original'] for f in doc['findings'] if f['enabled']]


def generate(engine, doc):
    engine.update_review(doc['id'], {'confirm': True})
    candidate = engine.generate(doc['id'])['documents'][-1]['candidate']
    assert candidate['valid']
    assert restore_text(candidate['text'], engine._state()['entities'])[0] == doc['segments'][0]['text']
    return candidate['text']


def test_boundary_can_only_shrink_after_exact_confirmation_and_undo(engine, monkeypatch):
    old = '本市云岭学院南校区'
    doc, (r,) = scan(engine, monkeypatch, '📝签订地点' + old, [old], ['云岭学院'])
    change = r['boundary_change']
    assert change['before'] == '【本市云岭学院南校区】'
    assert change['after'] == '本市【云岭学院】南校区'
    assert change['exposed'] == ['本市', '南校区']
    assert enabled(doc) == [old]
    assert doc['enhancement']['boundaries'] == 1
    for approval in [None, 'different']:
        before = deepcopy(engine._state())
        with pytest.raises(RedactorError, match='逐项核对'):
            choose(engine, doc, r, approved_boundary_id=approval)
        assert before == engine._state()
    choose(engine, doc, r, approved_boundary_id=r['id'])
    assert enabled(doc) == ['云岭学院']
    text = generate(engine, doc)
    assert '云岭' not in text and '本市' in text and '南校区' in text
    choose(engine, doc, r, 'pending')
    assert enabled(doc) == [old] and not doc['candidate'] and not doc['confirmed']
    assert restore_text(text, engine._state()['entities'])[0].endswith(old)


def test_adjacent_candidates_split_atomically_and_reverse(engine, monkeypatch):
    names = ['远峰大学', '碧海出版社']
    old = ''.join(names)
    doc, (item,) = scan(engine, monkeypatch, old + '合同', [old], names[::-1])
    assert item['boundary_change']['after'] == '【远峰大学】【碧海出版社】'
    assert not item['boundary_change']['exposed']
    choose(engine, doc, item)
    assert enabled(doc) == names
    assert generate(engine, doc).count('〔机构_') == 2
    choose(engine, doc, item, 'keep')
    assert enabled(doc) == [old]


@pytest.mark.parametrize('flag', ['manual', 'reviewed', 'excluded', 'split', 'group_id', 'target_split'])
def test_protected_choices_never_replaced_even_if_changed_after_suggestion(engine, monkeypatch, flag):
    full, short = '春屿科技有限公司', '春屿科技'
    doc, (item,) = scan(engine, monkeypatch, full, [short], [full])
    f = doc['findings'][0]
    if flag == 'excluded':
        f['enabled'] = False
    elif flag in ('manual', 'reviewed'):
        f[flag] = True
    elif flag == 'target_split':
        from local_redactor.mapping import entity_for
        entity_for(engine._state(), full, 'organization', force=True)
    else:
        engine._state()['entities'][0][flag] = True
    before = deepcopy(engine._state())
    with pytest.raises(RedactorError):
        choose(engine, doc, item)
    assert before == engine._state()
    engine.enhance(doc['id'])
    protected = next(r for r in doc['risks'] if r['source'] == 'has')
    assert protected['manual_only'] and protected['boundary_change']['locked']
    with pytest.raises(RedactorError):
        choose(engine, doc, protected, approved_boundary_id=protected['id'])


def test_batch_wont_expose_text_or_partially_commit(engine, monkeypatch):
    left, right = '向澜工作室', '暮云大学校区'
    doc, items = scan(engine, monkeypatch, left + '、' + right, ['向澜', right], [left, '暮云大学'])
    assert len(items) == 2
    before = deepcopy(engine._state())
    with pytest.raises(RedactorError, match='逐项核对'):
        engine.update_review(doc['id'], {'risk_decision': dict(
            ids=[x['id'] for x in items], decision='mask', approved_boundary_id=items[1]['id'])})
    assert before == engine._state()
    choose(engine, doc, items[0])
    assert set(enabled(doc)) == {left, right}


def test_ocr_high_risk_is_not_silently_resolved_by_retiring_a_selection(engine, monkeypatch):
    full, short = '春屿科技有限公司', '春屿科技'
    doc, (item,) = scan(engine, monkeypatch, full, [short], [full])
    doc['risks'].append(dict(id='ocr', level='high', decision='pending', source='ocr',
                             finding_id=doc['findings'][0]['id']))
    with pytest.raises(RedactorError, match='高风险'):
        choose(engine, doc, item)
    assert enabled(doc) == [short]
    engine.enhance(doc['id'])
    assert next(r for r in doc['risks'] if r['source'] == 'has')['manual_only']
    assert next(r for r in doc['risks'] if r['source'] == 'ocr')['decision'] == 'pending'


def test_accepted_boundary_survives_encrypted_reopen_and_can_be_undone(engine, monkeypatch):
    old = '海峰科技有限公司'
    doc, (r,) = scan(engine, monkeypatch, old, ['海峰科技'], [old])
    choose(engine, doc, r)
    path = engine.snapshot()['project']['path']
    engine.open_project(path, 'synthetic_password', remember=False)
    doc = engine._document(doc['id'])
    assert enabled(doc) == [old]
    choose(engine, doc, r, 'pending')
    assert enabled(doc) == ['海峰科技']


def test_review_panel_shows_differences_and_asks_before_exposure(engine, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox
    from local_redactor.review_risks import RiskPanel
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    old = '云岭学院<北区>'
    doc, (r,) = scan(engine, monkeypatch, old, [old], ['云岭学院'])
    panel = RiskPanel()
    panel.bind([doc], doc['id'])
    panel.focus_record(doc['id'], r['id'])
    assert '机构边界' in panel.items.currentItem().text()
    assert '【云岭学院】<北区>' in panel.details.text()
    assert panel.mask.text() == '核对边界'
    decisions = []
    panel.decide.connect(decisions.append)
    prompts = []
    def reject(_parent, _title, content, _buttons, default):
        prompts.append(content)
        assert default == QMessageBox.StandardButton.No
        return default
    monkeypatch.setattr(QMessageBox, 'question', reject)
    panel.mask.click()
    assert not decisions and '&lt;北区&gt;' in prompts[0]
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.Yes)
    panel.mask.click()
    assert decisions == [{'risk_decision': dict(ids=[r['id']], decision='mask', approved_boundary_id=r['id'])}]
    panel.close()
    app.processEvents()
