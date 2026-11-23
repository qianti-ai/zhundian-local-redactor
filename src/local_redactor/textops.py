from .errors import RedactorError


def apply_edits(text: str, edits: list[dict]) -> str:
    result, cursor = [], 0
    for item in sorted(edits, key=lambda e: (e['start'], e['end'])):
        start, end = item['start'], item['end']
        if not 0 <= start < end <= len(text) or start < cursor:
            raise RedactorError('overlap', '替换位置重叠或已经失效，请重新复核。')
        result.extend((text[cursor:start], item['replacement']))
        cursor = end
    result.append(text[cursor:])
    return ''.join(result)
