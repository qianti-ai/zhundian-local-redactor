"""Independent final-output scanner regressions; numbers are fabricated."""
import pytest

from local_redactor.validation import independent_number_findings


def hits(text):
    return list(independent_number_findings(text))


@pytest.mark.parametrize('number',[
    '11001234567890123456', '110012345678901234567',
    '1100'+'1234567890'*2, '1'+'0123456789'*3+'0',
])
def test_whole_long_accounts_with_or_without_label(number):
    for prefix in ('银行账号：', ''):
        text=prefix+number+'。'
        assert hits(text)==[{'kind':'bank_account','original':number,'start':len(prefix),'end':len(prefix)+len(number)}]


@pytest.mark.parametrize('number',['123456','123456789012345','1100 1234 5678 9012 3456',
                                     '1100-1234-5678-9012-3456','１１００　１２３４　５６７８　９０１２　３４５６',
                                     '1100－1234－5678－9012－3456'])
def test_labelled_grouped_and_fullwidth_numbers_keep_source_offsets(number):
    prefix='😀收款账号：\n'
    text=prefix+number+'\n付款金额：225000元'
    assert hits(text)==[{'kind':'bank_account','original':number,'start':len(prefix),'end':len(prefix)+len(number)}]


def test_account_is_not_merged_with_next_line_amount():
    number='11001234567890123456'
    result=hits('银行账号：'+number+'\n225000元')
    assert len(result)==1 and result[0]['original']==number


@pytest.mark.parametrize('text',[
    '银行账号：'+'2'*33,
    '2'*33,
    '合同编号：11001234567890123456',
    '订单号：11001234567890123456',
    '金额：12345678901234567890元',
    '12345678901234567890.00',
    '0.12345678901234567890',
    '1,12345678901234567890',
    '2026-11-16 2026-12-31',
    '2026年12月31日，675000元、225000元，共900000元。',
])
def test_no_partial_overflow_or_ordinary_date_amount_number_false_positive(text):
    assert not hits(text)


def test_labelled_account_wins_over_mobile_shaped_prefix_and_identity_shaped_value():
    for number in ('13812345678 123456789', '110101199001012352'):
        result=hits('银行账号：'+number)
        assert len(result)==1 and result[0]['kind']=='bank_account' and result[0]['original']==number


def test_independent_phone_id_email_and_credit_checks_remain_active():
    text='手机13812345678；证件11010119900101235X；邮箱demo@example.test；信用代码91350100M000100Y43。'
    assert {'phone','id_card','email','credit_code'} <= {item['kind'] for item in hits(text)}


def test_two_separate_mobile_numbers_are_not_joined_into_one_account():
    result=hits('13812345678 13912345678')
    assert [(h['kind'],h['original']) for h in result]==[('phone','13812345678'),('phone','13912345678')]


def test_unlabelled_grouped_account_is_one_complete_hit():
    value='1100 1234 5678 9012 3456'
    assert hits(value)==[{'kind':'bank_account','original':value,'start':0,'end':len(value)}]


def test_two_complete_long_accounts_are_scanned_separately():
    first='11001234567890123456';second='22001234567890123456'
    result=hits(first+' '+second)
    assert [(h['original'],h['start'],h['end']) for h in result]==[(first,0,20),(second,21,41)]


def test_labelled_or_conventionally_grouped_oversized_account_is_not_partially_scanned():
    assert not hits('银行账号：'+'2'*20+' '+'3'*20)
    assert not hits(' '.join(['1234']*9))


def test_contract_label_cannot_whitelist_a_plausible_numeric_identity():
    number='110101199001012352'
    assert any(item['original']==number for item in hits('证据编号：'+number))


def test_only_verified_account_closes_its_field_at_linebreak():
    from local_redactor.export_checks import detect_numbers
    from collections import Counter
    token='〔账户_abcdef123456_0001〕'
    def blocked(text):
        return bool(detect_numbers([text],{token},Counter()))
    assert not blocked('收款账号\n'+token+'\r\n327680.00元')
    assert blocked('账号\n123456')
    assert blocked('账号：'+token+'987654')
    assert blocked('账户：'+token+'\n0099817700000084')
    assert blocked('账户：'+token+'\n开户账号：789012')
    assert blocked('收款账号：'+token+'\n13812345678')
