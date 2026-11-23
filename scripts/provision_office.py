"""Build-time only: fetch and unpack pinned, official offline resources.

This script is never imported by the desktop application. Administrative MSI
extraction does not install LibreOffice on the build computer.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import urllib.request

BASE = Path(__file__).resolve().parents[1]
LO_VERSION = '26.8.3'
LO_URL = f'https://download.documentfoundation.org/libreoffice/stable/{LO_VERSION}/win/x86_64/LibreOffice_{LO_VERSION}_Win_x86-64.msi'
LO_SHA256 = '0e6918c273eabbdbbd800ee0dacbbf130a14c13c2e4cec861b06dd59e015bf94'
FONT_REVISION = 'f8d157532fbfaeda587e826d4cd5b21a49186f7c'
FONT_URL = f'https://raw.githubusercontent.com/notofonts/noto-cjk/{FONT_REVISION}/Sans/Variable/TTF/Subset/NotoSansSC-VF.ttf'
FONT_SHA256 = 'd68bafcb48a2707749396aa12bbbd833cb70401f3a9a689fd2902c7e0d295964'
FONT_LICENSE_URL = f'https://raw.githubusercontent.com/notofonts/noto-cjk/{FONT_REVISION}/Sans/LICENSE'
FONT_LICENSE_SHA256 = '6a73f9541c2de74158c0e7cf6b0a58ef774f5a780bf191f2d7ec9cc53efe2bf2'


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as file:
        for block in iter(lambda: file.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def fetch(url, target, expected):
    if target.is_file() and digest(target) == expected:
        return
    temporary = target.with_suffix(target.suffix + '.part')
    with urllib.request.urlopen(url, timeout=300) as response, temporary.open('wb') as out:
        shutil.copyfileobj(response, out)
    if digest(temporary) != expected:
        raise RuntimeError('Official resource checksum mismatch; refusing to use download.')
    temporary.replace(target)


def provision(skip_download=False):
    resources, downloads = BASE / 'resources', BASE / 'build' / 'downloads'
    resources.mkdir(exist_ok=True)
    downloads.mkdir(parents=True, exist_ok=True)
    lo = resources / 'libreoffice'
    lo.mkdir(exist_ok=True)
    fonts = resources / 'fonts'
    fonts.mkdir(exist_ok=True)
    installer = downloads / f'LibreOffice_{LO_VERSION}_Win_x86-64.msi'
    variable_font = downloads / 'NotoSansSC-VF.ttf'
    if not skip_download:
        fetch(LO_URL, installer, LO_SHA256)
        fetch(FONT_URL, variable_font, FONT_SHA256)
        fetch(FONT_LICENSE_URL, fonts / 'LICENSE.txt', FONT_LICENSE_SHA256)
    if not (lo / 'program' / 'soffice.exe').is_file():
        if digest(installer) != LO_SHA256:
            raise RuntimeError('MSI hash mismatch')
        completed = subprocess.run(['msiexec.exe', '/a', str(installer), '/qn',
                                    f'TARGETDIR={lo.resolve()}', '/L*v', str(downloads / 'lo-extract.log')],
                                   stdin=subprocess.DEVNULL, timeout=600,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if completed.returncode not in (0, 3010) or not (lo / 'program' / 'soffice.exe').is_file():
            raise RuntimeError('LibreOffice administrative extraction failed')
    extra_installer = lo / installer.name
    if extra_installer.exists():
        extra_installer.unlink()
    static_font = fonts / 'NotoSansSC-Regular.ttf'
    if not static_font.is_file():
        from fontTools.ttLib import TTFont
        from fontTools.varLib.instancer import instantiateVariableFont
        if digest(variable_font) != FONT_SHA256:
            raise RuntimeError('Font source hash mismatch')
        font = TTFont(variable_font)
        instantiateVariableFont(font, {'wght': 400}, inplace=True)
        font.save(static_font)
    office_fonts = lo / 'share' / 'fonts' / 'truetype'
    office_fonts.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(static_font, office_fonts / static_font.name)
    ocr = resources / 'ocr'
    ocr.mkdir(exist_ok=True)
    spec = importlib.util.find_spec('rapidocr_onnxruntime')
    if not spec or not spec.origin:
        raise RuntimeError('Install pinned rapidocr-onnxruntime build dependency first.')
    package = Path(spec.origin).parent
    for model in (package / 'models').glob('*.onnx'):
        shutil.copyfile(model, ocr / model.name)
    if len(list(ocr.glob('*.onnx'))) < 3:
        raise RuntimeError('OCR package does not contain all three local models.')
    metadata = {'libreoffice': {'version': LO_VERSION, 'url': LO_URL, 'sha256': LO_SHA256},
                'font': {'revision': FONT_REVISION, 'url': FONT_URL, 'source_sha256': FONT_SHA256,
                         'output_sha256': digest(static_font), 'license': 'SIL OFL 1.1'},
                'ocr': {'package': 'rapidocr-onnxruntime==1.4.4', 'models':
                        {p.name: digest(p) for p in ocr.glob('*.onnx')}}}
    (resources / 'office-assets.json').write_text(json.dumps(metadata, indent=2), encoding='utf-8')
    print(json.dumps({'libreoffice': str(lo), 'font': str(static_font), 'ocr_models': len(list(ocr.glob('*.onnx')))}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--skip-download', action='store_true')
    provision(parser.parse_args().skip_download)
