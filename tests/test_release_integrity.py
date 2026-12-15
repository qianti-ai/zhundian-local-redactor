"""A release may only reuse evidence for the exact executable and source bytes."""
import importlib
import json
from pathlib import Path
import shutil
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[1]


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/'scripts'))
    integrity = importlib.import_module('release_integrity')
    packager = importlib.import_module('package_windows_release')
    root = tmp_path/'checkout'
    bundle = root/'dist/ZhundianRedactor'
    for name, data in {
        'src/local_redactor/app.py': 'print("synthetic")',
        'src/local_redactor/assets/brand.png': 'synthetic image bytes',
        'scripts/desktop_entry.py': 'import local_redactor',
        'pyproject.toml': '[project]\nname="synthetic"',
        'uv.lock': 'version = 1',
        'dist/ZhundianRedactor/ZhundianRedactor.exe': 'synthetic executable bytes',
        'dist/ZhundianRedactor/_internal/runtime.dll': 'synthetic library bytes',
        'dist/ZhundianRedactor/_internal/resources/manifest.json': '{}',
        'artifacts/opensource-tests.xml': '<testsuites><testsuite tests="3" failures="0" errors="0" skipped="1"/></testsuites>',
    }.items():
        path = root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding='utf-8')
    evidence = integrity.write_build_provenance(root,bundle)
    common = {'passed': True,'runtime_unchanged': True,
              'executable_sha256': integrity.sha(bundle/'ZhundianRedactor.exe'),
              'runtime_bundle_sha256': evidence['runtime_bundle_sha256'],
              'private_host_path': 'C:/Users/private-user/client-contract.docx',
              'processes': [{'pid': 12345}]}
    write_json(root/'artifacts/packaged-launch-report.json', {
        **common, 'selftest': {'passed': True,'frozen': True,
                             'checks': list(packager.REQUIRED_SELFTEST_CHECKS)},
        'network_observation': {'observed_remote_connection': False,'remote_addresses': []}})
    write_json(root/'artifacts/gui-smoke-report.json', {
        **common, 'gui': {'passed': True,'frozen': True,'diagnostic_path': 'C:/Users/private-user/screen.png'}})
    write_json(root/'artifacts/packaging-dependencies.json', {
        'passed': True,'binaries': [{'source': 'C:/Users/private-user/runtime.dll'}]})
    return root,bundle,integrity,packager


def evidence(prepared):
    root,bundle,_,packager = prepared
    return packager.check_evidence(root,bundle,root/'artifacts/opensource-tests.xml')


def test_summary_does_not_publish_host_details(prepared):
    summary = evidence(prepared)
    text = json.dumps(summary)
    assert summary['tests'] == {'tests': 3,'failures': 0,'errors': 0,'skipped': 1}
    assert summary['packaged_selftest']['passed']
    assert 'private-user' not in text and '12345' not in text
    assert summary['network_observation']['packet_capture'] is False
    assert summary['network_observation']['network_disabled'] is False
    assert summary['not_executed']


@pytest.mark.parametrize('name',[
    'src/local_redactor/app.py', 'src/local_redactor/assets/brand.png', 'uv.lock'])
def test_changed_code_asset_or_lock_cannot_reuse_old_build(prepared, name):
    root,_,_,_ = prepared
    (root/name).write_text('changed after build', encoding='utf-8')
    with pytest.raises(RuntimeError, match='Source or dependency lock changed'):
        evidence(prepared)


def test_changed_bundled_library_cannot_reuse_acceptance(prepared):
    _,bundle,_,_ = prepared
    (bundle/'_internal/runtime.dll').write_bytes(b'tampered')
    with pytest.raises(RuntimeError, match='Runtime bundle changed'):
        evidence(prepared)


def test_build_filters_crash_reports_and_caches_from_resources_and_manifest(prepared):
    root, _, _, _ = prepared
    build = importlib.import_module('build_release')
    src = root/'resources'
    for name in ['app/test.DMP','app/debug.mdmp','app/local.log','app/old.pyc',
                 'app/__pycache__/stale.bin','app/license.txt','app/interface.py']:
        path = src/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(b'synthetic')
    build.write_manifest(src)
    dest = root/'staged'
    shutil.copytree(src,dest,ignore=build.ignored_resources)
    manifest = json.loads((dest/'manifest.json').read_text(encoding='utf-8'))
    assert set(manifest['files']) == {'app/license.txt','app/interface.py'}
    assert {p.relative_to(dest).as_posix() for p in dest.rglob('*') if p.is_file()} == (
        set(manifest['files']) | {'manifest.json'})


@pytest.mark.parametrize('mutation', [
    {'runtime_bundle_sha256': 'different-bundle'},
    {'passed': False},
    {'gui': {'passed': True,'frozen': False}},
])
def test_stale_or_unfrozen_gui_evidence_is_rejected(prepared,mutation):
    root,_,_,packager = prepared
    path = root/'artifacts/gui-smoke-report.json'
    write_json(path, {**packager.read(path), **mutation})
    with pytest.raises(RuntimeError):
        evidence(prepared)


@pytest.mark.parametrize('counts', [
    'tests="2" failures="1" errors="0"',
    'tests="2" failures="0" errors="1"',
    'tests="2" skipped="2"',
])
def test_failed_or_all_skipped_tests_cannot_publish(prepared,counts):
    root,_,_,_ = prepared
    (root/'artifacts/opensource-tests.xml').write_text('<testsuite '+counts+'/>', encoding='utf-8')
    with pytest.raises(RuntimeError, match='test report'):
        evidence(prepared)


def test_incomplete_selftest_or_observed_connection_requires_investigation(prepared):
    root,_,_,packager = prepared
    path = root/'artifacts/packaged-launch-report.json'
    report = packager.read(path)
    report['network_observation']['observed_remote_connection'] = True
    write_json(path,report)
    with pytest.raises(RuntimeError, match='remote connection'):
        evidence(prepared)
    report['network_observation']['observed_remote_connection'] = False
    report['selftest']['checks'].remove('docx_roundtrip')
    write_json(path,report)
    with pytest.raises(RuntimeError, match='all required checks'):
        evidence(prepared)


HAS_NOTICES = ('Apache-2.0.txt', 'NOTICE.md', 'llama.cpp-LICENSE', 'verified-sources.json')


def prepare_enhanced(prepared, *, omit=None, empty=None):
    root,standard,integrity,packager = prepared
    from prepare_has import SHA256
    bundle = root/'dist/enhanced/ZhundianRedactor'
    shutil.copytree(standard, bundle)
    licenses = bundle/'_internal/resources/licenses/has'
    licenses.mkdir(parents=True)
    for name in HAS_NOTICES:
        if name != omit:
            (licenses/name).write_text('' if name == empty else 'synthetic notice', encoding='utf-8')
    # Bind the evidence after creating the notices so the missing-file tests
    # reach the license checks instead of failing the runtime digest first.
    digest = integrity.runtime_digest(bundle)
    audit = root/'artifacts/enhanced'
    for path in (root/'artifacts').glob('*.json'):
        report = packager.read(path)
        if 'runtime_bundle_sha256' in report:
            report['runtime_bundle_sha256'] = digest
        write_json(audit/path.name, report)
    write_json(audit/'has-self-test.json', {
        'runtime_bundle_sha256': digest, 'executable_sha256': integrity.sha(bundle/'ZhundianRedactor.exe'),
        'model_sha256': SHA256, 'passed': True, 'ready': True, 'matched': 5, 'expected': 5,
        'elapsed_seconds': 2.5, 'private_host_path': 'C:/Users/private-user/model.gguf',
    })
    return root,bundle,integrity,packager


@pytest.mark.parametrize('change', [
    {'model_sha256': 'different-model'}, {'runtime_bundle_sha256': 'different-runtime'},
    {'executable_sha256': 'different-program'}, {'passed': False}, {'ready': False},
    {'matched': 4}, {'matched': 0, 'expected': 0},
])
def test_enhanced_publish_requires_exact_model_program_and_selftest(prepared, change):
    root,bundle,_,packager = prepare_enhanced(prepared)
    path = root/'artifacts/enhanced/has-self-test.json'
    write_json(path, {**packager.read(path), **change})
    with pytest.raises(RuntimeError, match='Enhanced model self-test'):
        packager.check_evidence(root, bundle, root/'artifacts/opensource-tests.xml', enhanced=True)


@pytest.mark.parametrize('name', HAS_NOTICES)
@pytest.mark.parametrize('condition', ['omit', 'empty'])
def test_enhanced_publish_requires_nonempty_notices(prepared, name, condition):
    root,bundle,_,packager = prepare_enhanced(prepared, **{condition: name})
    with pytest.raises(RuntimeError, match='Missing enhanced license or provenance'):
        packager.check_evidence(root, bundle, root/'artifacts/opensource-tests.xml', enhanced=True)


@pytest.mark.parametrize('enhanced', [False, True])
def test_archive_has_licenses_and_excludes_raw_reports_or_stray_files(prepared, enhanced):
    root,bundle,integrity,packager = prepare_enhanced(prepared) if enhanced else prepared
    for name in ('LICENSE','NOTICE','BRANDING.md','THIRD_PARTY_NOTICES.md','README.md',
                 'SECURITY.md','CONTRIBUTING.md','CHANGELOG.md'):
        (root/name).write_text('synthetic public documentation', encoding='utf-8')
    (root/'docs').mkdir()
    (root/'docs/使用指南.md').write_text('虚构操作说明', encoding='utf-8')
    (bundle/'client-contract.docx').write_bytes(b'never ship')
    (bundle/'验收报告').mkdir()
    (bundle/'验收报告/raw.json').write_text('private-user host path', encoding='utf-8')
    archive_path = packager.package(root, enhanced=enhanced)
    suffix = '-enhanced' if enhanced else ''
    assert archive_path.name == f'ZhundianRedactor-{packager.VERSION}-windows-x64{suffix}.zip'
    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        assert archive.testzip() is None
        assert 'ZhundianRedactor/LICENSE' in names
        assert 'ZhundianRedactor/docs/使用指南.md' in names
        assert 'ZhundianRedactor/_internal/runtime.dll' in names
        assert not any('raw.json' in p or 'client-contract' in p for p in names)
        public_report = archive.read('ZhundianRedactor/release-verification.json')
        assert b'private-user' not in public_report
        report = json.loads(public_report)
        assert report['edition'] == ('enhanced' if enhanced else 'open-source')
        assert report['version'] == packager.VERSION
        assert 'internal_only' not in report
        instructions = archive.read('ZhundianRedactor/先读我.txt').decode('utf-8')
        assert packager.VERSION in instructions
        assert ('增强版' if enhanced else '标准版') in instructions.splitlines()[0]
        if enhanced:
            assert 'HaS' in instructions and '增强识别' in instructions
            assert '仅内部' not in instructions
            assert report['has_self_test']['matched'] == report['has_self_test']['expected'] == 5
            for name in HAS_NOTICES:
                assert archive.read('ZhundianRedactor/_internal/resources/licenses/has/'+name)
        else:
            assert 'has_self_test' not in report
    assert archive_path.with_suffix('.zip.sha256').read_text().startswith(integrity.sha(archive_path))
