"""Conservative final-output number scanner, separate from detection/NER decisions."""
import re

CHECKS=(
    ('email',re.compile(r'[\w.+%\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}',re.ASCII)),
    ('phone',re.compile(r'(?<!\d)(?:\+?86[ -]?)?1[3-9][0-9][ -]?[0-9]{4}[ -]?[0-9]{4}(?!\d)')),
    ('phone',re.compile(r'(?<!\d)0[0-9]{2,3}[ -][0-9]{7,8}(?!\d)')),
    ('id_card',re.compile(r'(?<!\d)[0-9]{17}[Xx](?![0-9A-Za-z])')),
    ('credit_code',re.compile(r'(?<![A-Z0-9])[159Y][1239][0-9]{6}[0-9A-HJ-NPQRTUWXY]{10}(?![A-Z0-9])')),
)

# Keep this scan independent of detection/NER: normalize one codepoint to one
# codepoint so all reported spans and exemptions still refer to exact source text.
_SCAN_TRANSLATION = str.maketrans({
    **{chr(0xFF10+i):str(i) for i in range(10)},
    **{c:'-' for c in '‐‑‒–—−－'},
    '\u00a0':' ', '\u202f':' ', '\u3000':' ',
})
_NUMBER_RUN = re.compile(r'(?<![A-Za-z0-9])[0-9]+(?:[ \t-]+[0-9]+)*(?![A-Za-z0-9])')
_ACCOUNT_FIELD = re.compile(
    r'(?:银行(?:[账帐]号|卡号|[账帐]户(?:号码?|[账帐]号)?)|'
    r'(?:收款|付款|结算|开户|对公)(?:银行)?(?:[账帐]号|[账帐]户(?:号码?|[账帐]号)?)|'
    r'[账帐]号|[账帐]户(?:号码?)?|卡号)[\s:：﹕=＝]*$')
_PUBLIC_NUMBER_FIELD = re.compile(
    r'(?:证据|订单|流水|合同|发票|案卷|业务|附件|采购|项目|交易)'
    r'(?:编号|号码|号|编码|流水)?[\s:：﹕=＝]*$')
_MONEY_PREFIX = re.compile(r'(?:金额|合计|人民币|￥|¥)[\s:：]*$')
_MONEY_SUFFIX = re.compile(r'\s*(?:亿元|万元|元)(?:整|人民币)?')
_DATE_RUN = re.compile(r'(?:19|20)[0-9]{2}[- ][0-9]{1,2}[- ][0-9]{1,2}'
                       r'(?:[ \t-]+(?:19|20)[0-9]{2}[- ][0-9]{1,2}[- ][0-9]{1,2})*')
_PHONE_GROUP = re.compile(r'1[3-9][0-9]{9}')
_POSSIBLE_NUMERIC_ID = re.compile(r'[1-8][0-9]{5}(?:19|20)[0-9]{2}(?:0[1-9]|1[0-2])'
                                  r'(?:0[1-9]|[12][0-9]|3[01])[0-9]{4}')


def _public_or_money(scan,start,end,digits):
    prefix=re.split(r'[，,。；;]',scan[max(0,start-80):start])[-1]
    # Do not let a generic evidence/contract heading exempt an ID-shaped value.
    if _PUBLIC_NUMBER_FIELD.search(prefix) and not _POSSIBLE_NUMERIC_ID.fullmatch(digits):return True
    if _MONEY_PREFIX.search(prefix) or _MONEY_SUFFIX.match(scan[end:]):return True
    if start and scan[start-1] in '.,' and scan[start-2:start-1].isdigit():return True
    if scan[end:end+1] in {'.',','} and scan[end+1:end+2].isdigit():return True
    return False


def _account_candidates(scan):
    for match in _NUMBER_RUN.finditer(scan):
        value=match.group()
        digits=re.sub(r'[^0-9]','',value)
        # Full runs are matched before applying limits: never turn a 20/33-digit
        # source number into an apparently valid 19/32-digit prefix or suffix.
        prefix=re.split(r'[，,。；;]',scan[max(0,match.start()-80):match.start()])[-1]
        explicit=bool(_ACCOUNT_FIELD.search(prefix))
        if explicit:
            if 6<=len(digits)<=32:yield match.start(),match.end(),True
            continue
        else:
            if _public_or_money(scan,match.start(),match.end(),digits):continue
            if _DATE_RUN.fullmatch(value):continue
            groups=re.split(r'[ \t-]+',value)
            # A row containing several separate mobile numbers is not one bank
            # account; retain the ordinary independent phone checks below.
            if len(groups)>1 and all(_PHONE_GROUP.fullmatch(group) for group in groups):continue
            if len(groups)>1 and not all(2<=len(group)<=6 for group in groups):
                # Two complete accounts separated by a space are two fields,
                # not one oversized grouped account. Retain each entire run.
                for chunk in re.finditer(r'[0-9]+',value):
                    start,end=match.start()+chunk.start(),match.start()+chunk.end()
                    if 16<=len(chunk.group())<=32 and not _public_or_money(scan,start,end,chunk.group()):
                        yield start,end,False
                continue
        if 16<=len(digits)<=32:yield match.start(),match.end(),False


def independent_number_findings(text):
    scan=text.translate(_SCAN_TRANSLATION)
    accounts=list(_account_candidates(scan))
    # Explicit account labels govern the whole number, even when a group starts
    # like a mobile number or an 18-digit identifier. General account candidates
    # also occupy their complete source range so grouped tails cannot be omitted.
    occupied=[]
    for start,end,explicit in accounts:
        value=scan[start:end]
        kind='bank_account'
        if not explicit and CHECKS[-1][1].fullmatch(value):kind='credit_code'
        occupied.append((start,end))
        yield {'kind':kind,'original':text[start:end],'start':start,'end':end}
    for kind,pattern in CHECKS:
        for match in pattern.finditer(scan):
            start,end=match.span()
            if any(start<b and end>a for a,b in occupied):continue
            occupied.append((start,end))
            yield {'kind':kind,'original':text[start:end],'start':start,'end':end}
