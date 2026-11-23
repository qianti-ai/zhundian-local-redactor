"""Actual bundled conversion smoke tests; no installed Office/WPS is used."""
from pathlib import Path
import shutil
import subprocess

from docx import Document
from openpyxl import Workbook, load_workbook
from pypdf import PdfReader
import pytest

from local_redactor.runtime import Runtime

RESOURCES = Path(__file__).resolve().parents[1] / 'resources'


@pytest.fixture(scope='module')
def runtime():
    if not (RESOURCES / 'manifest.json').is_file():
        pytest.skip('Build offline resource manifest first')
    rt = Runtime(RESOURCES)
    rt._verify('libreoffice')
    return rt


def _old_format(runtime, source, target_dir, extension, filter_name):
    target_dir.mkdir(parents=True)
    profile = target_dir / 'profile'
    args = [str(runtime._soffice()), f'-env:UserInstallation={profile.resolve().as_uri()}',
            '--headless', '--nologo', '--norestore', '--convert-to', f'{extension}:{filter_name}',
            '--outdir', str(target_dir), str(source)]
    result = subprocess.run(args, capture_output=True, timeout=90,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    target = target_dir / (source.stem + '.' + extension)
    assert result.returncode == 0 and target.is_file(), 'Fixture legacy conversion failed'
    return target


def test_bundled_word_legacy_and_pdf(tmp_path, runtime):
    source = tmp_path / 'fixture.docx'
    document = Document()
    document.add_paragraph('原告张三，联系电话13812345678。')
    document.save(source)
    pdf = runtime.convert_office(source, tmp_path / 'pdf', 'pdf')
    assert '张三' in PdfReader(pdf).pages[0].extract_text()
    old_doc = _old_format(runtime, source, tmp_path / 'legacy', 'doc', 'MS Word 97')
    modern = runtime.convert_office(old_doc, tmp_path / 'modern', 'docx')
    assert '13812345678' in Document(modern).paragraphs[0].text
    wps = tmp_path / 'fixture.wps'
    shutil.copyfile(old_doc, wps)  # Kingsoft-compatible Word97 container path, not every historic WPS variant.
    modern_wps = runtime.convert_office(wps, tmp_path / 'wps', 'docx')
    assert '张三' in Document(modern_wps).paragraphs[0].text


def test_bundled_xls_and_formula_recalculation(tmp_path, runtime):
    source = tmp_path / 'fixture.xlsx'
    book = Workbook()
    book.active.append(['姓名', '张三'])
    book.active['A2'], book.active['B2'] = 2, '=A2*3'
    book.save(source)
    recalculated = runtime.convert_office(source, tmp_path / 'recalc', 'xlsx')
    assert load_workbook(recalculated, data_only=True).active['B2'].value == 6
    old_xls = _old_format(runtime, source, tmp_path / 'legacy', 'xls', 'MS Excel 97')
    modern = runtime.convert_office(old_xls, tmp_path / 'modern', 'xlsx')
    assert load_workbook(modern, data_only=True).active['B1'].value == '张三'


def test_deep_project_output_does_not_become_libreoffice_profile(tmp_path, runtime):
    source = tmp_path / 'source.docx'
    document = Document()
    document.add_paragraph('Deep project preview: 13812345678')
    document.save(source)
    # The caller's output file remains a legal Win32 path, but nesting a
    # LibreOffice profile under it would exceed MAX_PATH (the original bug).
    deep = tmp_path / ('a' * (210 - len(str(tmp_path)) - 1))
    assert len(str(deep / ('f' * 32 + '.pdf'))) < 260
    assert len(str(deep / ('office-' + 'f' * 32) / 'profile' / 'user' /
                   'registrymodifications.xcu')) > 260
    rendered = runtime.convert_office(source, deep, 'pdf')
    assert rendered.is_file()
    assert '13812345678' in PdfReader(rendered).pages[0].extract_text()
