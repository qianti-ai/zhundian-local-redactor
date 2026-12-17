"""Template-level holdout for deterministic recognition and export repairs.

All literals are invented. A split is assigned to a whole template, never
individual filled documents. These regression fixtures do not measure NER.
"""
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import unicodedata

import pytest

from local_redactor.detection import non_overlapping, rule_findings
from local_redactor.engine import Engine
from local_redactor.errors import RedactorError


CORPUS = json.loads((Path(__file__).parent / 'fixtures' / 'template_holdout.json').read_text('utf-8'))
SPLITS = ('development', 'holdout')


def test_split_is_by_template_not_by_filled_document():
    assert CORPUS['version'] == 1
    families, names, accounts = set(), set(), set()
    shapes = {}
    for split in SPLITS:
        shapes[split] = []
        assert len(CORPUS[split]) >= 2
        for group in CORPUS[split]:
            assert group['family'] not in families
            families.add(group['family'])
            # Catch reformatted copies, including copies with renamed placeholders.
            shape = re.sub(r'\{[^{}]+\}|\W|\d', '', group['template'])
            shapes[split].append(shape)
            assert len(group['cases']) >= 2
            for org, number, _, _ in group['cases']:
                digits = re.sub(r'\D', '', unicodedata.normalize('NFKC', number))
                assert org not in names and digits not in accounts
                names.add(org)
                accounts.add(digits)
    for dev in shapes['development']:
        for held in shapes['holdout']:
            assert SequenceMatcher(None, dev, held).ratio() < .80


def _cases():
    for split in SPLITS:
        for group in CORPUS[split]:
            for i, (org, account, amount, date) in enumerate(group['cases']):
                text = group['template'].format(org=org, account=account, amount=amount, date=date)
                yield pytest.param(text, org, account, amount, date, id=f"{split}-{group['family']}-{i}")


def _spans(rows):
    return sorted((r['start'], r['end'], r['kind'], r['original']) for r in rows)


@pytest.mark.parametrize('prefix', ['已经告知', '尚未委托', '2039年7月2日之前交付给', '7/12后转交给'])
def test_timed_actions_end_before_the_company(prefix):
    name = '虚构云舟设备有限公司'
    assert [r['original'] for r in rule_findings(prefix + name)] == [name]


@pytest.mark.parametrize('prefix,name', [
    ('', '虚构已通知识产权有限公司'), ('', '虚构七月委托投资有限公司'),
    ('', '18前支付给力有限公司'), ('甲方：', '已通知识产权有限责任公司'),
])
def test_date_fragments_and_action_words_inside_named_company_are_preserved(prefix, name):
    assert [r['original'] for r in rule_findings(prefix + name)] == [name]


@pytest.mark.parametrize('text,org,account,amount,date', list(_cases()))
def test_rules_and_repair_roundtrip(tmp_path, monkeypatch, text, org, account, amount, date):
    expected = sorted((m.start(), m.end(), kind, value)
                      for value, kind in ((org, 'organization'), (account, 'bank_account'))
                      for m in re.finditer(re.escape(value), text))
    assert text.count(org) >= 2 and text.count(account) == 1
    # Check all offsets, not only recall. Dates, amounts and generic company
    # references are negatives under the default policy.
    assert _spans(non_overlapping(rule_findings(text))) == expected
    engine = Engine(tmp_path / 'vault')
    try:
        monkeypatch.setattr(engine.runtime, '_verify', lambda *_: [])
        monkeypatch.setattr(engine.runtime, 'status', lambda: {'ready': True})
        monkeypatch.setattr(engine.detector, 'find',
                            lambda t, policy: non_overlapping(rule_findings(t, policy)))
        engine.create_project('虚构事项', 'offline-holdout', remember=False)
        uid = engine.import_text(text)['documents'][0]['id']
        predict = engine.detector.find_many
        omitted = {text.rindex(org), text.index(account)}

        def simulate_omissions(segments, policy):
            result = predict(segments, policy)
            assert _spans(result['text:0']) == expected
            result['text:0'] = [r for r in result['text:0'] if r['start'] not in omitted]
            return result

        # Exercise the real independent number scan and repeated-name check
        # on the same file, without depending on an installed NER model.
        monkeypatch.setattr(engine.detector, 'find_many', simulate_omissions)
        engine.detect(uid)
        engine.update_review(uid, {'confirm': True})
        blocked = engine.generate(uid)['documents'][0]
        assert not blocked['candidate']['valid']
        with pytest.raises(RedactorError):
            engine.export(uid, tmp_path / 'blocked')
        hints = [r for r in blocked['review_checks'] if r.get('action') == 'mark']
        assert _spans(hints) == [span for span in expected if span[0] in omitted]
        repair = {'ids': [r['id'] for r in hints], 'revision': blocked['revision']}
        fixed = engine.update_review(uid, {'repair': repair})['documents'][0]
        assert not fixed['confirmed'] and not fixed['candidate']
        assert _spans(f for f in fixed['findings'] if f['enabled']) == expected
        assert len({f['entity_id'] for f in fixed['findings'] if f['original'] == org}) == 1
        engine.update_review(uid, {'confirm': True})
        candidate = engine.generate(uid)['documents'][0]['candidate']
        assert candidate['valid']
        assert org not in candidate['text'] and account not in candidate['text']
        assert amount in candidate['text'] and date in candidate['text']
        output = engine.export(uid, tmp_path / 'out')['exported_path']
        assert engine.restore(output)['restored']['text'] == text
    finally:
        engine.close()
