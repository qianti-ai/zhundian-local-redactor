"""Portable path checks plus real process containment tests on macOS/POSIX."""
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from local_redactor import platform_paths, storage, worker
from local_redactor.errors import RedactorError
from local_redactor.runtime import Runtime


def test_mac_home_ignores_windows_and_xdg_environment(monkeypatch, tmp_path):
    monkeypatch.setattr(platform_paths.sys, 'platform', 'darwin')
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'wrong-windows'))
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path / 'wrong-xdg'))
    assert storage.app_home() == tmp_path / 'Library/Application Support/Zhundian/LocalRedactor'
    assert platform_paths.cache_home() == tmp_path / 'Library/Caches/Zhundian/LocalRedactor'


def test_windows_home_keeps_existing_projects(monkeypatch, tmp_path):
    monkeypatch.setattr(platform_paths.sys, 'platform', 'win32')
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    assert storage.app_home() == tmp_path / 'Zhundian/LocalRedactor'
    assert platform_paths.cache_home() == storage.app_home()


def test_frozen_mac_resources_do_not_use_frameworks(monkeypatch, tmp_path):
    contents = tmp_path / 'ZhundianRedactor.app/Contents'
    monkeypatch.setattr(platform_paths.sys, 'platform', 'darwin')
    monkeypatch.setattr(platform_paths.sys, 'frozen', True, raising=False)
    monkeypatch.setattr(platform_paths.sys, '_MEIPASS', str(contents / 'Frameworks'), raising=False)
    monkeypatch.setattr(platform_paths.sys, 'executable', str(contents / 'MacOS/ZhundianRedactor'))
    assert platform_paths.bundled_resources() == contents / 'Resources/resources'


def test_mac_office_never_selects_windows_binary(monkeypatch, tmp_path):
    monkeypatch.setattr(platform_paths.sys, 'platform', 'darwin')
    runtime = Runtime.__new__(Runtime)
    runtime.root = tmp_path
    windows = tmp_path / 'libreoffice/program/soffice.exe'
    windows.parent.mkdir(parents=True)
    windows.touch()
    expected = tmp_path / 'libreoffice/LibreOffice.app/Contents/MacOS/soffice'
    assert runtime._soffice() == expected
    expected.parent.mkdir(parents=True)
    expected.touch()
    assert runtime._soffice() == expected


@pytest.mark.parametrize('folder', ['Library/Mobile Documents/com~apple~CloudDocs',
                                  'Library/CloudStorage/OneDrive-Example'])
def test_restore_refuses_mac_cloud_provider_roots(monkeypatch, tmp_path, folder):
    monkeypatch.setattr(storage.sys, 'platform', 'darwin')
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    with pytest.raises(RedactorError) as error:
        storage.local_restore_destination(tmp_path / folder / 'returned.docx')
    assert error.value.code == 'sync_folder'


def test_posix_permissions_fail_closed(monkeypatch, tmp_path):
    target = tmp_path / 'private'
    target.mkdir()
    monkeypatch.setattr(storage, 'os', SimpleNamespace(name='posix', getuid=lambda: target.stat().st_uid))
    monkeypatch.setattr(storage.sys, 'platform', 'darwin')
    def denied(*args, **kwargs):
        raise subprocess.CalledProcessError(1, ['chmod'])
    monkeypatch.setattr(storage.subprocess, 'run', denied)
    with pytest.raises(RedactorError) as error:
        storage.restrict(target)
    assert error.value.code == 'permissions'


def test_converter_timeout_freezes_and_kills_all_descendants(monkeypatch):
    calls = []
    # Include an unrelated process; it must never receive a signal.
    snapshot = SimpleNamespace(stdout='100 1\n101 100\n102 101\n999 1\n')
    monkeypatch.setattr(worker, 'os', SimpleNamespace(kill=lambda pid, sig: calls.append((pid, sig))))
    monkeypatch.setattr(worker, 'signal', SimpleNamespace(SIGSTOP=19, SIGKILL=9))
    monkeypatch.setattr(worker.subprocess, 'run', lambda *a, **k: snapshot)
    worker.terminate_posix_tree(100)
    assert {pid for pid, sig in calls if sig == 9} == {100, 101, 102}
    assert all((pid, 19) in calls for pid in (100, 101, 102))
    assert calls[-1] == (100, 9)


def test_posix_worker_isolates_before_engine_start(monkeypatch):
    calls = []
    monkeypatch.setattr(worker, 'os', SimpleNamespace(name='posix',
        setsid=lambda: calls.append('session'), umask=lambda mask: calls.append(mask)))
    monkeypatch.setattr(worker, 'worker_main', lambda *a: calls.append('engine'))
    worker.isolated_worker_main(None, None, {})
    assert calls == ['session', 0o077, 'engine']


def test_posix_worker_does_not_start_without_isolation(monkeypatch):
    def denied():
        raise OSError('setsid unavailable')
    monkeypatch.setattr(worker, 'os', SimpleNamespace(name='posix', setsid=denied))
    outbox = queue.Queue()
    monkeypatch.setattr(worker, 'worker_main', lambda *a: pytest.fail('Unsafe worker started'))
    worker.isolated_worker_main(None, outbox, {})
    assert outbox.get_nowait()['event'] == 'fatal'


def test_orphaned_worker_stops_its_group(monkeypatch):
    calls = []
    monkeypatch.setattr(worker, 'os', SimpleNamespace(getppid=lambda: 1, getpid=lambda: 100,
                        killpg=lambda pid, sig: calls.append((pid, sig))))
    monkeypatch.setattr(worker, 'signal', SimpleNamespace(SIGKILL=9))
    worker._watch_parent(99, SimpleNamespace(wait=lambda timeout: False))
    assert calls == [(100, 9)]


def _session_with_child(marker):
    os.setsid()
    child = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(60)'])
    Path(marker).write_text(str(child.pid))
    time.sleep(60)


@pytest.mark.skipif(os.name == 'nt', reason='Requires real POSIX process groups')
def test_real_bridge_cancellation_stops_descendants(tmp_path):
    import psutil
    context = worker.mp.get_context('spawn')
    marker = tmp_path / 'child.pid'
    bridge = worker.ProcessBridge.__new__(worker.ProcessBridge)
    bridge.inbox, bridge.outbox = context.Queue(), context.Queue()
    bridge.job = None
    bridge.process = context.Process(target=_session_with_child, args=(str(marker),))
    bridge.process.start()
    try:
        deadline = time.monotonic() + 10
        while not marker.is_file() and time.monotonic() < deadline:
            time.sleep(.05)
        assert marker.is_file()
        child = psutil.Process(int(marker.read_text()))
        bridge.stop()
        deadline = time.monotonic() + 5
        while child.is_running() and time.monotonic() < deadline:
            if child.status() == psutil.STATUS_ZOMBIE:
                break
            time.sleep(.05)
        assert not child.is_running() or child.status() == psutil.STATUS_ZOMBIE
    finally:
        if bridge.process is not None:
            bridge.stop()


@pytest.mark.skipif(os.name == 'nt', reason='Requires real POSIX process signals')
def test_real_converter_timeout_stops_child(tmp_path):
    import psutil  # Test-only dependency, never imported by the application.
    marker = tmp_path / 'child.pid'
    code = ('import subprocess,sys,time; from pathlib import Path; '
            'p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(60)"]); '
            'Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(60)')
    process = subprocess.Popen([sys.executable, '-c', code, str(marker)], start_new_session=True)
    try:
        deadline = time.monotonic() + 10
        while not marker.is_file() and time.monotonic() < deadline:
            time.sleep(.05)
        assert marker.is_file()
        child = psutil.Process(int(marker.read_text()))
        worker.terminate_posix_tree(process.pid)
        process.wait(timeout=5)
        deadline = time.monotonic() + 5
        while child.is_running() and time.monotonic() < deadline:
            if child.status() == psutil.STATUS_ZOMBIE:
                break
            time.sleep(.05)
        assert not child.is_running() or child.status() == psutil.STATUS_ZOMBIE
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=5)
