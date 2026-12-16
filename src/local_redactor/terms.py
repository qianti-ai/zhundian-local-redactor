"""Document-local catalogue fields and explicitly reviewed matter terminology.

A reversible token is historical data. Its existence is never a reason to
automatically mark the same literal elsewhere.
"""
from __future__ import annotations

from collections import defaultdict
import re

from .has import standalone_region, within_token


_FIELDS = {
    "产品名称": "product", "产品名": "product", "商品名称": "product", "软件名称": "product",
    "服务产品名称": "product", "品牌名称": "product", "制剂名称": "drug", "药品名称": "drug",
    "药品通用名称": "drug", "药品商品名称": "drug", "药名": "drug", "药品名": "drug",
}
_FIELD = re.compile(r"(?:^|[\s’”。，、；;：:.\d）)】])(?P<label>" + "|".join(_FIELDS) +
                    r")[ \t]*[：:＝=][ \t]*(?P<value>[^，,。\n\r；;\t]{2,160})")
_SERVICE = re.compile(r"(?:使用许可及相关服务|使用许可和相关服务|许可及相关服务|使用许可)$")
_SKIP = re.compile(r"^(?:无|其他|不适用|产品|服务|药品|商品|软件|合同|项目|平台|系统|本产品|数据库|名称|"
                   r"略|待定|未提供|保密|[甲乙丙丁]方|[AaBb]方|(?:详?见|参照|按照|依据|由[甲乙]|以[甲乙]|按需|应当|另行).*)$")
_ORGANISATION = re.compile(r"(?:公司|大学|研究院|研究所|委员会|学院|医院|事务所|合作社|银行|分行|支行)$")
_PROSE = re.compile(r"不得|可以|甲方应|乙方应|为准|包括以下|如下|另行|应符合|属于|根据本|[:：=]|_{2,}|[□…]")
_FORM = r"(?:缓释片|咀嚼片|分散片|胶囊|口服液|颗粒剂?|注射液|滴眼液|软膏|丸剂|片剂|片|丸)"
_DRUG = re.compile(
    r"(?:[《<〈“「『\"‘]|关于|药品名称[：:]?|药品[“\"：:]?|品种[“\"：:]?|本品为|^)"
    r"(?:关于)?(?:[《<〈“「『\"‘])?"
    r"(?P<name>[\u4e00-\u9fffA-Za-z0-9·-]{2,14}?"+_FORM+r")"
    r"(?=全国|区域|市场|药品|生产|代理|销售|经销|项目|合作|的|[>〉》”」』\"’、，,。；;（( \n]|$)"
)
_NOT_MEDICINE = re.compile(r"^(?:提供|其中|该产品|申请|推荐|销售|供货|经销|上述|本合同|采购|关于|委托|甲方|乙方|被告|原告)|图片|相片|影片|胶片|芯片|照片|宣传片|动画片|纪录片|切片|卡片|名片|样片|肉丸|鱼丸|视频片|药片|饮片|碎片|贴片广告|短片|底片|样品片")
_MEDICAL = re.compile(r"药[品物厂店业]|医药|制药|用药|医疗|处方|剂型|批文|国药准字|胶囊|口服液|注射液|滴眼液")
_SOFT_KINDS = {'organization', 'product', 'drug'}
_SWITCH = {'date':'dates', 'amount':'amounts', 'region':'regions'}


def reviewed_terms(state):
    """Get positive review decisions, excluding split/ambiguous spellings."""
    ids = {e['id']: e for e in state['entities']}
    ambiguous = {e['original'] for e in ids.values() if e.get('split')}
    choices = defaultdict(set)
    for doc in state['documents']:
        for f in doc.get('findings', ()):
            if (not f.get('enabled', True) or f.get('superseded') or f.get('segment_id') == 'filename'
                    or not (f.get('manual') or f.get('reviewed'))):
                continue
            e = ids.get(f.get('entity_id'))
            if not e or e.get('inactive') or not e.get('enabled', True):
                continue
            kind, value = e['kind'], e['original']
            if (value in ambiguous or len(value.strip()) < 2 or value != f.get('original')
                    or kind in _SWITCH and not state.get('policy', {}).get(_SWITCH[kind])):
                continue
            choices[value].add(kind)
    return {word: next(iter(kinds)) for word, kinds in choices.items() if len(kinds) == 1}


def _names(value, kind):
    for part in value.split('、'):
        word = _SERVICE.sub('', part.strip()).strip(' \t“”「」"')
        if not 2 <= len(word) <= 64 or not any(c.isalpha() for c in word):
            continue
        if (_SKIP.fullmatch(word) or _PROSE.search(word) or _ORGANISATION.search(word)
                or standalone_region(word)):
            continue
        yield word, kind


def _catalogue(segments):
    """Read labelled fields, worksheet columns and quoted pharmaceutical names."""
    terms = {}
    columns = {}
    medical = any(_MEDICAL.search(s["text"]) for s in segments if s["id"] != "filename")
    for seg in segments:
        if seg['id'] == 'filename':
            continue
        text = seg['text']
        loc = seg.get('location', {})
        for m in _FIELD.finditer(text):
            terms.update(_names(m['value'], _FIELDS[m['label']]))
        if loc.get('column') is not None:
            key = (loc.get('sheet_index'), loc['column'])
            label = text.strip(' ：:\t')
            if label in _FIELDS:
                columns[key] = _FIELDS[label]
            elif label in {'序号','规格','数量','日期','单价','金额','姓名','联系人','备注','电话','地址','账号','名称'}:
                columns.pop(key, None)
            elif key in columns and not re.search(r"[\r\n,，。；;]", text):
                terms.update(_names(text, columns[key]))
        for m in _DRUG.finditer(text):
            word = m['name']
            context = text[m.end():]
            if _NOT_MEDICINE.search(word):
                continue
            # A bare beginning can be a broken OCR line or a whole clause.
            # Require a short name and a title cue before learning it.
            if m.start("name") == 0 and (
                    len(word) > 8 or re.search(r"年度|公司|原告|被告|支付|[将把的为]", word)
                    or context and not re.match(r"全国|区域|市场|代理|经销|项目|合作", context)):
                continue
            if medical or (m.start("name") and re.match(r"全国市场|区域经销|药品生产", context)):
                terms[word] = 'drug'
    return terms


def _find_terms(terms):
    literals = sorted((w for w in terms if not w.isdigit()), key=lambda w: (-len(w), w))
    if not literals:
        return None
    # Use literal matching, never interpret case-specific names as expressions.
    return re.compile('|'.join(map(re.escape, literals)))


def apply_terms(doc, state, predictions):
    """Apply exact findings only. Never shorten an existing protected span."""
    segments = doc['segments']
    trusted = reviewed_terms(state)
    local = _catalogue(segments)
    terms = {**local, **trusted}
    pattern = _find_terms(terms)
    regions = state.get('policy', {}).get('regions', False)
    for seg in segments:
        text = seg['text']
        dest = predictions[seg['id']]
        if not regions:
            dest[:] = [p for p in dest if not (p['kind'] in {'address','region','organization'} and standalone_region(p['original']))]
        if not terms:
            continue
        if text in terms:
            hits = [(0, len(text), text)]
        elif pattern:
            hits = ((m.start(), m.end(), m.group()) for m in pattern.finditer(text))
        else:
            continue
        for start, end, word in hits:
            if within_token(text, start, end):
                continue
            kind = terms[word]
            overlaps = [p for p in dest if start < p['end'] and p['start'] < end]
            if overlaps:
                if len(overlaps) == 1 and (overlaps[0]['start'], overlaps[0]['end']) == (start, end):
                    if word not in trusted or overlaps[0]['kind'] == kind:
                        continue
                if kind not in _SOFT_KINDS or any(
                        p['kind'] not in _SOFT_KINDS or p['start'] < start or p['end'] > end for p in overlaps):
                    continue
                dest[:] = [p for p in dest if p not in overlaps]
            dest.append({'start':start, 'end':end, 'original':word, 'kind':kind,
                         'confidence':1.0 if word in trusted else .95,
                         'source':'reviewed_term' if word in trusted else 'catalogue'})
