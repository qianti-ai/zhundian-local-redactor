"""Maintainer-only export of portable models/fonts; no client data included."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
RELEASE = 'v0.1.0-alpha.1'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def export(resources, output):
    resources = resources.resolve()
    source_manifest = json.loads((resources/'manifest.json').read_text(encoding='utf-8'))['files']
    payload = {}
    for component in ('ner', 'ocr', 'fonts', 'licenses'):
        for path in sorted((resources/component).rglob('*')):
            if not path.is_file():
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(resources):
                raise RuntimeError('Resource links are not accepted in a portable archive.')
            name = path.relative_to(resources).as_posix()
            data = path.read_bytes()
            expected = source_manifest.get(name)
            expected = expected.get('sha256') if isinstance(expected, dict) else expected
            if sha(data) != expected:
                raise RuntimeError(f'Resource hash does not match the existing build: {name}')
            payload[name] = data
    for name in ('ner/model.onnx', 'ner/config.json', 'ner/tokenizer.json', 'fonts/NotoSansSC-Regular.ttf'):
        if name not in payload:
            raise RuntimeError(f'Required portable asset missing: {name}')
    payload['ner/LICENSE'] = (ROOT/'LICENSE').read_bytes()
    payload['licenses/RESOURCE_SOURCES.txt'] = (
        'Portable resources for Zhundian Local Redactor open-source alpha.\n'
        'These are third-party models/fonts, not customer documents or reversible dictionaries.\n'
        'NER: https://huggingface.co/shibing624/bert4ner-base-chinese\n'
        'Revision: 5d660ed2aa9da482bf2d99c6bc8cf2ce66758f6a; Apache-2.0; ONNX dynamic QInt8 export.\n'
        'OCR: rapidocr-onnxruntime==1.4.4; https://github.com/RapidAI/RapidOCR\n'
        'Font: https://github.com/notofonts/noto-cjk; SIL OFL 1.1; see fonts/LICENSE.txt.\n'
        'Included dependency license copies describe the source export environment; native builds regenerate their own notices.\n'
        'LibreOffice and platform-dependent libraries are NOT included in this portable archive.\n'
    ).encode('utf-8')
    manifest = json.dumps({'version':1,'files':{n:sha(data) for n,data in sorted(payload.items())}},
                          ensure_ascii=False, indent=2).encode('utf-8')
    payload['portable-manifest.json'] = manifest
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name, data in sorted(payload.items()):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    with output.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    lock = {'version':1, 'release':RELEASE,
            'url':f'https://github.com/yanzcc/zhundian-local-redactor/releases/download/{RELEASE}/portable-assets.zip',
            'sha256':digest, 'manifest_sha256':sha(manifest)}
    (ROOT/'resources/portable-assets.lock.json').write_text(json.dumps(lock,indent=2)+'\n',encoding='utf-8')
    output.with_suffix('.zip.sha256').write_text(f'{digest}  {output.name}\n',encoding='utf-8')
    print(json.dumps({'asset':str(output),'bytes':output.stat().st_size,'sha256':digest,'files':len(payload)}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--resources', type=Path, default=ROOT/'resources')
    parser.add_argument('--output', type=Path, default=ROOT/'build/release/portable-assets.zip')
    args = parser.parse_args()
    export(args.resources, args.output)
