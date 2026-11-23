"""Immutable, fictional lawyer trial materials and expected rejection cases."""
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest
from pypdf import PdfReader

from local_redactor.mapping import restore_text
from local_redactor.office import analyze_office


ROOT = Path(__file__).resolve().parents[1]
PACK = Path(__file__).parent / 'fixtures/documents'


class NoOCR:
    def ocr(self, image):
        return []


def test_pack_bytes_match_fixed_version_manifest():
    manifest = json.loads((PACK / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['fictional'] and manifest['fixture_pack_version'] == 1
    assert len(manifest['files']) == 9  # Eight materials plus the Chinese guide.
    for name, details in manifest['files'].items():
        data = (PACK / name).read_bytes()
        assert len(data) == details['bytes']
        assert hashlib.sha256(data).hexdigest() == details['sha256']


def test_office_fixture_failures_are_intentional(tmp_path):
    for source in sorted(PACK.glob('*.docx')) + sorted(PACK.glob('*.xlsx')):
        doc = analyze_office(source, tmp_path/source.stem, NoOCR())
        blocking = {issue['code'] for issue in doc['issues'] if issue['blocking']}
        assert blocking == ({'formula_cache_missing'} if source.name.startswith('04_') else set())
        if source.name.startswith('01_'):
            text = '\n'.join(s['text'] for s in doc['segments'])
            assert '张三' in text and '13800001234' in text and '13899991234' in text
            assert '王五' not in text  # Existing deletion is accepted for outbound.
        if source.name.startswith('03_'):
            assert any(s['text'] == '12500.5' for s in doc['segments'])
            assert any(s['state'] == 'veryHidden' for s in doc['metadata']['sheets'])


def test_pdf_fixture_has_mixed_rotation_hidden_layer_and_attachment():
    pdf = PdfReader(next(PACK.glob('*.pdf')))
    assert len(pdf.pages) == 3
    assert pdf.pages[2].rotation == 90
    assert len(pdf.attachments) == 1
    assert '王五' in pdf.pages[2].extract_text()
    assert '张三' in pdf.pages[0].extract_text()
    assert len(pdf.pages[1].images) >= 1


def test_return_exception_fixture_must_block_restoration():
    original = next(PACK.glob('08_*.txt')).read_text(encoding='utf-8')
    restored, edits, issues = restore_text(original, [])
    assert restored == original and edits == []
    assert issues and all(issue['blocking'] for issue in issues)
    assert any(issue['code'] == 'unknown_token' for issue in issues)


def test_pack_rebuild_is_byte_identical(tmp_path):
    font = ROOT/'resources/fonts/NotoSansSC-Regular.ttf'
    if not font.is_file():
        pytest.skip('Fixed local fixture font not provisioned in this checkout')
    spec = importlib.util.spec_from_file_location('fixture_builder', ROOT/'scripts/build_fixture_pack.py')
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    builder.build(tmp_path, font)
    assert (tmp_path/'manifest.json').read_bytes() == (PACK/'manifest.json').read_bytes()
