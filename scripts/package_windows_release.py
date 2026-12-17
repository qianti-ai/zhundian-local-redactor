"""Publish a Windows ZIP only after exact-bundle acceptance passes."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET
import zipfile
from release_integrity import runtime_digest, source_digest, sha
from build_release import local_artifact

ROOT = Path(__file__).resolve().parents[1]
VERSION = '0.2.0-beta.7'
REQUIRED_SELFTEST_CHECKS = {'bundled_resources_verified','txt_roundtrip','docx_roundtrip',
                           'xlsx_roundtrip','png_roundtrip','backup_reopen','native_gui_render','protected_project_history'}


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def check_evidence(root, bundle, tests_path, *, enhanced=False):
    artifacts = root/'artifacts'
    if enhanced:
        artifacts = artifacts/'enhanced'
    provenance = read(artifacts/'windows-build-provenance.json')
    current = runtime_digest(bundle)
    if provenance.get('source_sha256') != source_digest(root):
        raise RuntimeError('Source or dependency lock changed after build; rebuild before publishing.')
    if provenance.get('runtime_bundle_sha256') != current:
        raise RuntimeError('Runtime bundle changed after build; repeat build and acceptance.')
    reports = {}
    for name in ('packaged-launch-report.json','gui-smoke-report.json'):
        report = read(artifacts/name)
        if not report.get('passed') or not report.get('runtime_unchanged'):
            raise RuntimeError('Acceptance did not pass: '+name)
        if report.get('runtime_bundle_sha256') != current or report.get('executable_sha256') != sha(bundle/'ZhundianRedactor.exe'):
            raise RuntimeError('Acceptance is for a different runtime bundle: '+name)
        diagnostic = report.get('selftest') if name.startswith('packaged') else report.get('gui')
        if not isinstance(diagnostic,dict) or diagnostic.get('passed') is not True or diagnostic.get('frozen') is not True:
            raise RuntimeError('Actual frozen-program result missing: '+name)
        reports[name] = report
    native = read(artifacts/'packaging-dependencies.json')
    if not native.get('passed'):
        raise RuntimeError('Native dependency audit failed.')
    parsed = ET.parse(tests_path).getroot()
    suites = [parsed] if parsed.tag == 'testsuite' else list(parsed.iter('testsuite'))
    counts = {key:sum(int(suite.get(key,0)) for suite in suites) for key in ('tests','failures','errors','skipped')}
    if counts['tests'] <= counts['skipped'] or counts['failures'] or counts['errors']:
        raise RuntimeError('Current test report is empty or has failures.')
    launch = reports['packaged-launch-report.json']
    completed_checks = set(launch['selftest'].get('checks',[]))
    if not REQUIRED_SELFTEST_CHECKS.issubset(completed_checks):
        raise RuntimeError('Frozen self-test did not complete all required checks.')
    if launch.get('network_observation',{}).get('observed_remote_connection') is True:
        raise RuntimeError('Frozen acceptance observed a remote connection; investigate before publishing.')
    # Raw reports contain host paths, PIDs and network addresses; publish only
    # relevant scope/results and immutable hashes.
    extra = {}
    if enhanced:
        result = read(artifacts/'has-self-test.json')
        from prepare_has import SHA256
        if (result.get('runtime_bundle_sha256') != current or result.get('executable_sha256') != sha(bundle/'ZhundianRedactor.exe')
                or result.get('model_sha256') != SHA256 or not result.get('passed') or not result.get('ready')
                or not result.get('expected') or result.get('matched') != result['expected']):
            raise RuntimeError('Enhanced model self-test did not match the exact frozen build.')
        licenses = bundle/'_internal/resources/licenses/has'
        for name in ('Apache-2.0.txt', 'NOTICE.md', 'llama.cpp-LICENSE', 'verified-sources.json'):
            if not (licenses/name).is_file() or not (licenses/name).stat().st_size:
                raise RuntimeError('Missing enhanced license or provenance: '+name)
        extra = {'has_self_test':{k:result[k] for k in
                 ('model_sha256','passed','matched','expected','elapsed_seconds')}}
    return {**extra,'schema':1,'version':VERSION,'edition':'enhanced' if enhanced else 'open-source','status':'prerelease',
        'created_utc':datetime.now(timezone.utc).isoformat(),'platform':'windows-x64',
        'source_sha256':provenance['source_sha256'],'runtime_bundle_sha256':current,
        'dependency_lock_sha256':provenance['dependency_lock_sha256'],
        'resources_manifest_sha256':provenance['resources_manifest_sha256'],
        'tests':counts,'packaged_selftest':{'passed':True,'checks':sorted(REQUIRED_SELFTEST_CHECKS)},
        'gui_startup':{'passed':True},
        'native_dependency_audit':{'passed':True,'binary_count':len(native.get('binaries',[]))},
        'network_observation':{'method':'connection-table sampling',
            'observed_remote_connection':launch.get('network_observation',{}).get('observed_remote_connection'),
            'packet_capture':False,'network_disabled':False},
        'not_executed':['Clean Windows 10/11 without Python/Office and physically disconnected network',
            'Full network capture including DNS and all converter subprocesses',
            'Independent legal corpus accuracy and interactive user acceptance',
            'Live external AI platform roundtrip','macOS native build and installation',
            'Scale/performance measurements for this exact open-source build'],
        'limitations':'Synthetic local tests and development-host execution; no zero-residual-data guarantee.'}


def package(root=ROOT, tests_path=None, *, enhanced=False):
    root = Path(root).resolve()
    distribution = root/'dist/enhanced' if enhanced else root/'dist'
    bundle = distribution/'ZhundianRedactor'
    tests_path = Path(tests_path) if tests_path else root/'artifacts/opensource-tests.xml'
    report = check_evidence(root,bundle,tests_path,enhanced=enhanced)
    (bundle/'release-verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    for name in ('LICENSE','NOTICE','BRANDING.md','THIRD_PARTY_NOTICES.md','README.md','SECURITY.md','CONTRIBUTING.md','CHANGELOG.md'):
        shutil.copy2(root/name,bundle/name)
    if (root/'docs').is_dir():
        shutil.copytree(root/'docs',bundle/'docs',dirs_exist_ok=True)
    (bundle/'先读我.txt').write_text(
        ('准典本地脱敏 · 增强版 ' if enhanced else '准典本地脱敏 · 标准版 ')+VERSION+'\n\n'
        + ('已含 HaS 0.6B Q4。常规识别后，可在“脱敏复核”点击“增强识别”并逐项核对建议。\n'
           if enhanced else '本版含常规识别、扫描件补读和印章复核。需要 HaS 补查时请另选增强版。\n')
        + '这是 Windows 64 位便携测试版。完整解压，再双击 ZhundianRedactor.exe；不要单独复制 EXE。\n'
        '依赖、字体、OCR/NER 模型和 LibreOffice 已随包提供，不需要另外安装 Python 或 Office。\n'
        '先用“固定虚构样本”练习。新建事项 → 导入文件 → 识别并复核 → 确认复核并生成预览 → 导出脱敏成果。\n'
        '只对外发送检查过的脱敏成果。原件、字典与事项备份留在本机。返回稿导入原事项后核对还原结果。\n'
        '自动识别和 OCR 可能漏报，签名、印章、图片及低质量扫描件尤其需要逐页复核。\n'
        '妥善保存事项密码；没有服务器找回功能。不要把还原稿误传到外部平台。\n'
        '当前版本通过开发机虚构材料自检，不代表已经通过干净电脑、完整联网监测或真实客户材料验收。\n'
        '详细指南见 docs/使用指南.md；验证范围见 release-verification.json。\n'
        '项目：https://github.com/qianti-ai/zhundian-local-redactor\n',encoding='utf-8')
    allowed_files = {'ZhundianRedactor.exe','运行虚构材料自检.cmd','release-verification.json','先读我.txt',
        'LICENSE','NOTICE','BRANDING.md','THIRD_PARTY_NOTICES.md','README.md','SECURITY.md','CONTRIBUTING.md','CHANGELOG.md'}
    allowed_dirs = {'_internal','固定虚构样本','docs'}
    paths = [p for p in bundle.rglob('*') if p.is_file() and
        (p.relative_to(bundle).parts[0] in allowed_dirs or p.relative_to(bundle).as_posix() in allowed_files)]
    if any(p.is_symlink() or not p.resolve().is_relative_to(bundle) for p in paths):
        raise RuntimeError('Unexpected linked file in release payload.')
    if any(local_artifact(part) for path in paths for part in path.relative_to(bundle).parts):
        raise RuntimeError('Crash dump, local log or bytecode cache in release payload. Rebuild first.')
    suffix = '-enhanced' if enhanced else ''
    target = distribution/f'ZhundianRedactor-{VERSION}-windows-x64{suffix}.zip'
    pending = target.with_suffix('.zip.partial')
    with zipfile.ZipFile(pending,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=1,
                         allowZip64=True,strict_timestamps=False) as archive:
        for path in sorted(paths):
            archive.write(path,'ZhundianRedactor/'+path.relative_to(bundle).as_posix())
    with zipfile.ZipFile(pending) as archive:
        bad = archive.testzip()
        if bad:
            raise RuntimeError('Release archive failed CRC verification: '+bad)
    if runtime_digest(bundle) != report['runtime_bundle_sha256']:
        raise RuntimeError('Runtime changed while packaging; final archive not published.')
    pending.replace(target)
    checksum = sha(target)
    target.with_suffix('.zip.sha256').write_text(checksum+'  '+target.name+'\n',encoding='ascii')
    print(json.dumps({'archive':str(target),'bytes':target.stat().st_size,'sha256':checksum,
        'tests':report['tests'],'status':'prerelease'},ensure_ascii=False))
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tests',type=Path,default=ROOT/'artifacts/opensource-tests.xml')
    parser.add_argument('--enhanced',action='store_true')
    args = parser.parse_args()
    package(tests_path=args.tests,enhanced=args.enhanced)


if __name__ == '__main__':
    main()
