"""Synthetic account lengths/grouping regressions; no customer data fixtures."""
from pathlib import Path

import pytest

from local_redactor.detection import Detector, non_overlapping, rule_findings


ACCOUNT='11001234567890123456'


def accounts(text):
    return [item for item in non_overlapping(rule_findings(text)) if item['kind']=='bank_account']


@pytest.mark.parametrize('label',['银行账号','银行帐号','收款账号','开户账号','对公账户','账户号码','卡号'])
def test_labelled_twenty_digit_account_is_complete(label):
    text=label+'：'+ACCOUNT
    assert [(f['original'],f['start'],f['end']) for f in accounts(text)]==[(ACCOUNT,len(label)+1,len(text))]
    assert len([f for f in rule_findings(text) if f['kind']=='bank_account'])==1


@pytest.mark.parametrize('size',[6,10,15,16,19,20,21,24,32])
def test_labelled_account_range_is_not_a_card_length_rule(size):
    value=('2034567890'*4)[:size]
    found=accounts('收款账号：'+value+'。')
    assert len(found)==1 and found[0]['original']==value


@pytest.mark.parametrize('size',[16,19,20,24,32])
def test_unlabelled_long_numeric_source_is_one_complete_candidate(size):
    value=('2034567890'*4)[:size]
    assert [f['original'] for f in accounts(value)]==[value]


@pytest.mark.parametrize('value',[
    '1100 1234 5678 9012 3456', '1100-1234-5678-9012-3456',
    '１１００　１２３４　５６７８　９０１２　３４５６',
    '１１００－１２３４－５６７８－９０１２－３４５６',
    '１１００１２３４５６７８９０１２３４５６',
])
def test_grouped_and_full_width_accounts_preserve_exact_original_offsets(value):
    text='😀银行账号：'+value+'。'
    found=accounts(text)
    assert len(found)==1 and found[0]['original']==value
    assert text[found[0]['start']:found[0]['end']]==value
    assert [f['original'] for f in accounts(value)]==[value]


@pytest.mark.parametrize('separator',['\n','\r\n','：\n','：\r\n  '])
def test_label_can_wrap_without_swallowing_next_amount_line(separator):
    text='银行账号'+separator+ACCOUNT+'\n225000元\n2026年12月31日'
    assert [f['original'] for f in accounts(text)]==[ACCOUNT]


@pytest.mark.parametrize('text',[
    '银行账号：'+'2'*33,
    '银行账号：'+'2222 '*8+'22',
    '2222 '*8+'22',
    '账号：12345',
    '金额：225000元，日期2026年12月31日',
    '2026-11-16 2027-12-31',
    '2026 11 16 2027 12 31',
    '金额：1234 5678 9012 3456元',
    '手机：13812345678 13912345678',
    '合同编号：'+ACCOUNT,
    '订单编号：'+ACCOUNT,
    '流水号：'+ACCOUNT,
    'A'+ACCOUNT+'B',
])
def test_unrelated_numbers_and_oversized_values_are_not_partial_accounts(text):
    assert not accounts(text)


def test_same_line_account_does_not_swallow_money_after_it():
    text='银行账号：'+ACCOUNT+' 225000元'
    assert [f['original'] for f in accounts(text)]==[ACCOUNT]


def test_account_label_overrides_valid_identity_shape_but_credit_code_keeps_its_type():
    identity='110101199001012352'
    assert [f['original'] for f in accounts('银行账号：'+identity)]==[identity]
    assert not accounts('统一社会信用代码：911101087000123456')
    assert not accounts('身份证号码：'+identity)


def test_find_many_numeric_account_needs_no_ner_and_has_source_offsets(tmp_path):
    detector=Detector(tmp_path)
    segments=[{'id':'n','text':ACCOUNT,'location':{'sheet':'账户','cell':'B2'}},
              {'id':'amount','text':'225000','location':{'amount_hint':True,'scalar_type':'int'}}]
    found=detector.find_many(segments)
    assert found['n']==[{'start':0,'end':20,'original':ACCOUNT,'kind':'bank_account','confidence':.8}]
    assert found['amount']==[]


def test_batching_does_not_borrow_bank_label_from_other_page(tmp_path):
    detector=Detector(tmp_path)
    # Use the same rule matcher as the real batched detector; no model dependency.
    detector.find=lambda text,policy=None:non_overlapping(rule_findings(text,policy))
    segments=[{'id':'label','text':'银行账号：','location':{'page':0}},
              {'id':'different','text':'225000元','location':{'page':1}},
              {'id':'account','text':ACCOUNT,'location':{'page':1}}]
    found=detector.find_many(segments)
    assert not found['different'] and not found['label']
    assert found['account'][0]['original']==ACCOUNT
