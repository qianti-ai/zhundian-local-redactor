import hashlib
import importlib.util
import json
from pathlib import Path
import stat
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def portable():
    spec = importlib.util.spec_from_file_location('portable_assets_under_test', ROOT/'scripts/provision_portable.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture_archive(tmp_path, portable, *, extra=None, missing=None, changed=None):
    source = {name: ('synthetic '+name).encode() for name in portable.REQUIRED}
    source.update({'ocr/test_det.onnx': b'det', 'ocr/test_rec.onnx': b'rec',
                   'ocr/test_cls.onnx': b'cls', 'licenses/example/LICENSE': b'synthetic license'})
    if missing:
        source.pop(missing)
    manifest = {'version':1, 'files':{name:hashlib.sha256(data).hexdigest() for name,data in source.items()}}
    raw = json.dumps(manifest).encode()
    archive = tmp_path/'portable-assets.zip'
    with zipfile.ZipFile(archive, 'w') as output:
        output.writestr('portable-manifest.json', raw)
        for name,data in source.items():
            output.writestr(name, changed if name == 'ner/model.onnx' and changed is not None else data)
        if extra:
            for info,data in extra:
                output.writestr(info,data)
    lock = {'version':1, 'release':'v0.1.0-alpha.1',
            'url':'https://github.com/yanzcc/zhundian-local-redactor/releases/download/v0.1.0-alpha.1/portable-assets.zip',
            'sha256':portable.digest(archive), 'manifest_sha256':hashlib.sha256(raw).hexdigest()}
    (tmp_path/'resources').mkdir(exist_ok=True)
    (tmp_path/'resources/portable-assets.lock.json').write_text(json.dumps(lock))
    return archive,lock


def test_local_archive_prepares_usable_manifest_without_download(portable, tmp_path, monkeypatch):
    archive,lock=fixture_archive(tmp_path, portable)
    monkeypatch.setattr(portable, 'download', lambda *_: pytest.fail('Must use local archive'))
    portable.provision(tmp_path, archive)
    resources=tmp_path/'resources'
    runtime=json.loads((resources/'manifest.json').read_text())
    assert runtime['files']['ner/model.onnx']==portable.digest(resources/'ner/model.onnx')
    assert not (resources/'libreoffice').exists()  # Native converter is a separate step.
    assert portable.verified_local(resources, lock)
    portable.provision(tmp_path)  # Exact local files are reusable offline.


def test_corrupt_archive_never_overwrites_existing_resources(portable, tmp_path):
    archive,lock=fixture_archive(tmp_path, portable)
    marker=tmp_path/'resources/ner/model.onnx'
    marker.parent.mkdir()
    marker.write_bytes(b'existing')
    with archive.open('ab') as stream:
        stream.write(b'tampered')
    with pytest.raises(RuntimeError, match='SHA-256'):
        portable.provision(tmp_path, archive)
    assert marker.read_bytes()==b'existing'
    assert not (tmp_path/'resources/manifest.json').exists()


@pytest.mark.parametrize('name', ['../escape', '/absolute', 'ner/../../escape',
                                 'ner\\..\\escape', 'ner/model.onnx:stream', 'ner/NUL.txt'])
def test_rejects_archive_paths_before_writing_resources(portable, tmp_path, name):
    archive,lock=fixture_archive(tmp_path, portable, extra=[(name,b'attack')])
    with pytest.raises(RuntimeError):
        portable.provision(tmp_path, archive)
    assert not (tmp_path/'resources/ner').exists()


def test_rejects_zip_symlinks(portable, tmp_path):
    link=zipfile.ZipInfo('ner/link')
    link.create_system=3
    link.external_attr=(stat.S_IFLNK|0o777)<<16
    archive,lock=fixture_archive(tmp_path, portable, extra=[(link,b'../../outside')])
    with pytest.raises(RuntimeError, match='链接'):
        portable.provision(tmp_path, archive)
    assert not (tmp_path/'resources/ner').exists()


def test_checks_each_file_even_when_archive_checksum_is_correct(portable, tmp_path):
    archive,lock=fixture_archive(tmp_path, portable, changed=b'wrong-model')
    with pytest.raises(RuntimeError, match='文件摘要'):
        portable.provision(tmp_path, archive)
    assert not (tmp_path/'resources/ner').exists()


def test_missing_ocr_component_is_not_silently_accepted(portable, tmp_path):
    archive,lock=fixture_archive(tmp_path, portable, missing='ocr/test_cls.onnx')
    with pytest.raises(RuntimeError, match='OCR'):
        portable.provision(tmp_path, archive)


def test_resource_expansion_limit(portable, tmp_path, monkeypatch):
    archive,lock=fixture_archive(tmp_path, portable)
    monkeypatch.setattr(portable,'MAX_EXTRACTED',20)
    with pytest.raises(RuntimeError, match='展开大小'):
        portable.provision(tmp_path, archive)


def test_local_checksum_reuse_detects_changed_model_but_allows_native_licenses(portable,tmp_path):
    archive,lock=fixture_archive(tmp_path,portable)
    portable.provision(tmp_path,archive)
    resources=tmp_path/'resources'
    (resources/'licenses/example/LICENSE').write_bytes(b'Mac wheel license')
    assert portable.verified_local(resources,lock)
    (resources/'ner/model.onnx').write_bytes(b'changed')
    assert portable.verified_local(resources,lock) is None


def test_rejects_unpinned_or_foreign_asset_url(portable,tmp_path):
    archive,lock=fixture_archive(tmp_path,portable)
    lock['url']='https://example.com/portable-assets.zip'
    (tmp_path/'resources/portable-assets.lock.json').write_text(json.dumps(lock))
    with pytest.raises(RuntimeError,match='固定 GitHub'):
        portable.provision(tmp_path,archive)


def test_install_failure_restores_old_components_and_manifests(portable,tmp_path,monkeypatch):
    archive,lock=fixture_archive(tmp_path,portable)
    portable.provision(tmp_path,archive)
    resources=tmp_path/'resources'
    (resources/'ner/model.onnx').write_bytes(b'old-model')
    before={name:(resources/name).read_bytes() for name in ('portable-manifest.json','manifest.json')}
    original=Path.replace
    def fail_once(path,target):
        if path.name=='ocr' and path.parent.name=='verified':
            raise OSError('Simulated filesystem failure')
        return original(path,target)
    monkeypatch.setattr(Path,'replace',fail_once)
    with pytest.raises(OSError,match='filesystem failure'):
        portable.provision(tmp_path,archive)
    assert (resources/'ner/model.onnx').read_bytes()==b'old-model'
    assert all((resources/name).read_bytes()==raw for name,raw in before.items())
