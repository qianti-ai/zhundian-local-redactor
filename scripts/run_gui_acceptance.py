"""Exercise the actual frozen Windows GUI outside the source checkout."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import psutil
from release_integrity import runtime_digest, sha

ROOT = Path(__file__).resolve().parents[1]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--executable', type=Path, default=ROOT/'dist/ZhundianRedactor/ZhundianRedactor.exe')
    parser.add_argument('--destination', type=Path, default=ROOT/'artifacts/gui-smoke')
    parser.add_argument('--report', type=Path, default=ROOT/'artifacts/gui-smoke-report.json')
    args = parser.parse_args(argv)
    if os.name != 'nt':
        raise SystemExit('This acceptance launcher requires Windows.')
    executable, destination = args.executable.resolve(), args.destination.resolve()
    if destination.exists():
        raise SystemExit('Use a new --destination; prior diagnostic results are never overwritten.')
    bundle_hash = runtime_digest(executable.parent)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    report = {'schema':1, 'passed':False, 'synthetic_only':True,
              'executable_sha256':sha(executable), 'runtime_bundle_sha256':bundle_hash,
              'scope':'Frozen GUI, Chinese font and worker startup; not interactive user acceptance.',
              'network_disabled':False}
    blocked = {'pythonpath','pythonhome','zd_redactor_resources','qt_plugin_path',
               'qt_qpa_platform_plugin_path','qml2_import_path'}
    environment = {k:v for k,v in os.environ.items() if k.lower() not in blocked}
    windows = Path(os.environ.get('SystemRoot', r'C:\Windows'))
    environment['PATH'] = os.pathsep.join((str(windows/'System32'),str(windows)))
    environment['PYTHONNOUSERSITE'] = '1'
    members, process = {}, None
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix='zd-gui-launch-') as outside:
            with args.report.with_suffix('.stdout.log').open('wb') as stdout, args.report.with_suffix('.stderr.log').open('wb') as stderr:
                startup = subprocess.STARTUPINFO()
                startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startup.wShowWindow = subprocess.SW_HIDE
                process = subprocess.Popen([str(executable),'--gui-smoke-test',str(destination)],
                    cwd=outside,env=environment,stdin=subprocess.DEVNULL,stdout=stdout,stderr=stderr,
                    startupinfo=startup,creationflags=subprocess.CREATE_NO_WINDOW)
                parent = psutil.Process(process.pid)
                members[(parent.pid,parent.create_time())] = parent
                while process.poll() is None:
                    for member in list(members.values()):
                        try:
                            for child in member.children(recursive=True):
                                members[(child.pid,child.create_time())] = child
                        except psutil.NoSuchProcess:
                            pass
                    if time.monotonic()-started > 180:
                        raise TimeoutError('Frozen GUI startup exceeded 180 seconds.')
                    time.sleep(.1)
                report['exit_code'] = process.returncode
                result_file = destination/'gui-smoke.json'
                result = json.loads(result_file.read_text(encoding='utf-8')) if result_file.is_file() else {}
                report['gui'] = result
                report['passed'] = process.returncode == 0 and result.get('passed') is True and result.get('frozen') is True
    except Exception as exc:
        report['error'] = {'type':type(exc).__name__,'message':str(exc)}
    finally:
        lingering = []
        time.sleep(.3)
        for (pid,created),member in reversed(list(members.items())):
            try:
                if member.is_running() and member.create_time() == created:
                    lingering.append(pid)
                    member.kill()
            except psutil.Error:
                pass
        if process is not None:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                report['passed'] = False
                report['cleanup_failed'] = True
        report['lingering_owned_pids_at_exit'] = lingering
        try:
            report['runtime_unchanged'] = runtime_digest(executable.parent) == bundle_hash
        except Exception:
            report['runtime_unchanged'] = False
        report['passed'] = bool(report['passed'] and not lingering and report['runtime_unchanged'])
        report['seconds'] = round(time.monotonic()-started,3)
        args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'passed':report['passed'],'report':str(args.report)},ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
