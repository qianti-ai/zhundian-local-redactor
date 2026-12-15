"""Build offline release; no build operations are run by the application."""
import hashlib
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import ast

ROOT=Path(__file__).resolve().parents[1]


def build_environment():
    """Resolve native dependencies from the selected Python and Windows only.

    A developer PATH may contain Poppler's versioned ICU, which has the same
    filename as Windows ICU but lacks the unversioned symbols Qt requires.
    """
    blocked={'pythonpath','pythonhome','qt_plugin_path','qml2_import_path','qt_qpa_platform_plugin_path'}
    environment={key:value for key,value in os.environ.items() if key.lower() not in blocked}
    windows=Path(os.environ.get('SystemRoot',r'C:\Windows'))
    environment['PATH']=os.pathsep.join(str(path) for path in (
        Path(sys.executable).parent,Path(sys.base_prefix),windows/'System32',windows))
    environment['PYTHONNOUSERSITE']='1'
    return environment


def audit_native_sources(staging=None, work=ROOT/'build', reports=ROOT/'artifacts'):
    """Fail a release if PyInstaller resolved DLLs from unrelated host tools."""
    windows=Path(os.environ.get('SystemRoot',r'C:\Windows')).resolve()
    allowed=[Path(sys.prefix).resolve(),Path(sys.base_prefix).resolve(),windows]
    if staging is not None: allowed.append(staging.resolve())
    toc=ast.literal_eval((work/'ZhundianRedactor'/'Analysis-00.toc').read_text(encoding='utf-8'))
    binaries=[]
    def visit(value):
        if isinstance(value,(tuple,list)):
            if len(value)==3 and isinstance(value[2],str) and value[2] in {'BINARY','EXTENSION'}:
                source=Path(value[1]).resolve()
                if not any(source.is_relative_to(folder) for folder in allowed):
                    raise RuntimeError(f'Unexpected native dependency outside Python/Windows: {source}')
                binaries.append({'destination':value[0],'source':str(source)})
            else:
                for item in value: visit(item)
    visit(toc)
    report=reports/'packaging-dependencies.json';report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps({'allowed_roots':[str(path) for path in allowed],
                                 'binaries':binaries,'passed':True},ensure_ascii=False,indent=2),encoding='utf-8')


def local_artifact(name):
    return name.casefold() == '__pycache__' or name.casefold().endswith(
        ('.dmp', '.mdmp', '.dump', '.pyc', '.pyo', '.log'))


def ignored_resources(directory, names):
    return [name for name in names if local_artifact(name)]


def write_manifest(resources):
    """Hash the final resource tree, including any re-signed native components."""
    resources = Path(resources).resolve()
    files = {}
    for file in sorted(resources.rglob('*')):
        if file.is_symlink() and not file.resolve().is_relative_to(resources):
            raise RuntimeError('Resource symlink points outside the bundled resource tree.')
        if any(local_artifact(part) for part in file.relative_to(resources).parts):
            continue
        if file.is_file() and file != resources/'manifest.json':
            with file.open('rb') as stream:
                files[file.relative_to(resources).as_posix()] = hashlib.file_digest(stream, 'sha256').hexdigest()
    (resources/'manifest.json').write_text(json.dumps({'version':1,'files':files},ensure_ascii=False,indent=2),encoding='utf-8')


def prepare(resource_root=None):
    import rapidocr_onnxruntime
    resources=Path(resource_root) if resource_root is not None else ROOT/'resources'
    resources.mkdir(parents=True, exist_ok=True)
    models=Path(rapidocr_onnxruntime.__file__).parent/'models'
    (resources/'ocr').mkdir(exist_ok=True)
    for file in models.glob('*.onnx'): shutil.copy2(file,resources/'ocr'/file.name)
    office = ('libreoffice/LibreOffice.app/Contents/MacOS/soffice' if sys.platform == 'darwin'
              else 'libreoffice/program/soffice.exe')
    required=[resources/'ner/model.onnx',resources/'ner/tokenizer.json',resources/'ner/config.json',
              resources/'fonts/NotoSansSC-Regular.ttf',resources/office]
    missing=[str(p.relative_to(resources)) for p in required if not p.exists()]
    if missing: raise SystemExit('Offline resources missing: '+', '.join(missing))
    licenses=resources/'licenses'; licenses.mkdir(exist_ok=True)
    names=['PySide6','PySide6_Essentials','PySide6_Addons','shiboken6','pypdfium2','rapidocr-onnxruntime','onnxruntime','tokenizers','cryptography','openpyxl','python-docx','lxml','reportlab','Pillow','msoffcrypto-tool','numpy','pypdf','opencv-python','PyYAML','Shapely','pyclipper','six','packaging','flatbuffers','et_xmlfile','cffi','pycparser','olefile','typing_extensions','charset-normalizer']
    notices=[]
    for name in names:
        dist=metadata.distribution(name)
        notices.append({'name':name,'version':dist.version,'project_urls':dist.metadata.get_all('Project-URL') or [],'license':dist.metadata.get('License-Expression') or dist.metadata.get('License') or 'See bundled license files'})
        dest=licenses/name; dest.mkdir(exist_ok=True)
        for file in dist.files or []:
            if any(x in str(file).lower() for x in ['license','copying','notice']) and dist.locate_file(file).is_file():
                # Preserve file hierarchy where license basenames repeat.
                relative=Path(str(file).replace('..','_'))
                target=dest/relative; target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(dist.locate_file(file),target)
    (licenses/'third-party-components.json').write_text(json.dumps(notices,ensure_ascii=False,indent=2),encoding='utf-8')
    write_manifest(resources)
    return resources


if __name__=='__main__':
    if sys.platform == 'darwin' and '--assets-only' not in sys.argv:
        raise SystemExit('macOS: run scripts/build_macos.py to build the app and DMG.')
    resources=(ROOT/'resources' if '--with-has' in sys.argv else prepare())
    if '--assets-only' in sys.argv: raise SystemExit(0)
    if (resources/'has').exists():
        raise SystemExit('Optional HaS assets must be staged outside shared resources.')
    work, output, reports = ROOT/'build', ROOT/'dist', ROOT/'artifacts'
    staging = None
    optional = ['--exclude-module','llama_cpp']
    if '--with-has' in sys.argv:
        import tempfile
        import prepare_has
        work, output, reports = work/'enhanced', output/'enhanced', reports/'enhanced'
        work.mkdir(exist_ok=True, parents=True)
        stage = tempfile.TemporaryDirectory(dir=work)
        staging = Path(stage.name)/'python'
        prepare_has.extract(staging)
        from release_integrity import source_files
        initial_sources = source_files(ROOT)
        optional = prepare_has.pyinstaller_args(staging) + [
            '--workpath',str(work),'--specpath',str(work),'--distpath',str(output)]
    environment = build_environment()
    if staging is not None:
        environment['PYINSTALLER_CONFIG_DIR'] = str(work/'pyinstaller-cache')
    subprocess.run([sys.executable,'-m','PyInstaller','--noconfirm','--clean','--windowed','--onedir','--name','ZhundianRedactor','--paths',str(ROOT/'src'),'--collect-data','local_redactor','--collect-all','pypdfium2','--collect-all','rapidocr_onnxruntime','--collect-all','tokenizers','--collect-binaries','onnxruntime','--collect-data','onnxruntime','--exclude-module','torch','--exclude-module','transformers','--exclude-module','onnx','--exclude-module','onnxruntime.quantization','--exclude-module','pytest',*optional,str(ROOT/'scripts'/'desktop_entry.py')],cwd=ROOT,env=environment,check=True)
    audit_native_sources(staging, work, reports)
    dest=output/'ZhundianRedactor'
    # LibreOffice is a separate process with a private native dependency tree.
    # Passing it through --add-data makes PyInstaller reclassify its DLLs as
    # binaries, recursively flattening dependencies into the Python runtime.
    shutil.copytree(resources,dest/'_internal'/'resources',dirs_exist_ok=True,ignore=ignored_resources)
    if staging is not None:
        target = dest/'_internal'/'resources'
        prepare_has.bundle(target, staging)
        prepare(target)
        stage.cleanup()
    for name in ['README.md','LICENSE','NOTICE','BRANDING.md','THIRD_PARTY_NOTICES.md','SECURITY.md','CHANGELOG.md']:
        if (ROOT/name).exists(): shutil.copy2(ROOT/name,dest/name)
    if (ROOT/'docs').is_dir(): shutil.copytree(ROOT/'docs',dest/'docs',dirs_exist_ok=True)
    reports=dest/'验收报告';reports.mkdir(exist_ok=True)
    for name in ['acceptance-report.json','raster-scale.json','tabular-scale.json','detection-evaluation.json','detection-evaluation-baseline.json','packaged-launch-report.json','tests.xml']:
        if staging is None and (ROOT/'artifacts'/name).exists(): shutil.copy2(ROOT/'artifacts'/name,reports/name)
    fixtures=dest/'固定虚构样本';fixtures.mkdir(exist_ok=True)
    for file in (ROOT/'tests'/'fixtures').glob('*.json'): shutil.copy2(file,fixtures/file.name)
    if (ROOT/'tests'/'fixtures'/'documents').is_dir(): shutil.copytree(ROOT/'tests'/'fixtures'/'documents',fixtures/'documents',dirs_exist_ok=True)
    # A clean PC can run the same self-test directly without Python or a development checkout.
    (dest/'运行虚构材料自检.cmd').write_text('@echo off\nset "ZD_TEST_DIR=%LOCALAPPDATA%\\Zhundian\\LocalRedactor\\diagnostics\\run-%RANDOM%-%RANDOM%"\nstart "" /wait "%~dp0ZhundianRedactor.exe" --self-test "%ZD_TEST_DIR%"\nexplorer "%ZD_TEST_DIR%"\n',encoding='ascii')
    from release_integrity import write_build_provenance
    if staging is None:
        write_build_provenance(ROOT, dest)
    else:
        # The two editions require independent acceptance reports.
        from release_integrity import source_digest, runtime_digest, sha
        audit = ROOT/'artifacts/enhanced'
        executable = dest/'ZhundianRedactor.exe'
        runtime_sha = runtime_digest(dest)
        with tempfile.TemporaryDirectory() as diag:
            subprocess.run([str(executable), '--has-self-test', diag], cwd=diag,
                           env=environment, check=True, timeout=180)
            check = json.loads((Path(diag)/'has-self-test.json').read_text(encoding='utf-8'))
        if not check.get('passed') or check.get('model_sha256') != prepare_has.SHA256:
            raise RuntimeError('Frozen HaS self-test did not pass.')
        check.update(runtime_bundle_sha256=runtime_sha, executable_sha256=sha(executable))
        (audit/'has-self-test.json').write_text(json.dumps(check, indent=2), encoding='utf-8')
        if source_files(ROOT) != initial_sources:
            raise RuntimeError('Source changed during enhanced build. Please rebuild.')
        (audit/'windows-build-provenance.json').write_text(json.dumps({
            'schema': 1, 'edition': 'enhanced', 'source_files': initial_sources,
            'source_sha256': source_digest(ROOT), 'runtime_bundle_sha256': runtime_sha,
            'dependency_lock_sha256': sha(ROOT/'uv.lock'),
            'resources_manifest_sha256': sha(target/'manifest.json')}, indent=2), encoding='utf-8')
    print(dest)
