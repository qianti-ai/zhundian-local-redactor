"""Offline startup. All inputs are synthetic and no converter is launched."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import queue
import threading

import pytest

from local_redactor import runtime
from local_redactor.engine import Engine
from local_redactor.errors import RedactorError
from local_redactor.platform_paths import soffice_candidates
from local_redactor.worker import worker_main


@pytest.fixture
def assets(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, 'cache_home', lambda: tmp_path / 'scratch')
    root = tmp_path / 'resources'
    binary = soffice_candidates(root)[0]
    files = {}
    for path in [binary, root/'fonts/font.ttf', root/'ocr/model', root/'ner/model',
                 *(root/'libreoffice'/f'item-{i:03d}' for i in range(128))]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'fixture')
        files[path.relative_to(root).as_posix()] = hashlib.sha256(b'fixture').hexdigest()
    binary.chmod(0o700)
    (root/'manifest.json').write_text(json.dumps({'files': files}), encoding='utf8')
    return root


def block_office(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = runtime._sha256
    calls = []
    def hold(path):
        if path.name == 'item-000':
            entered.set()
            assert release.wait(10)
        calls.append((path, threading.get_ident()))
        return original(path)
    monkeypatch.setattr(runtime, '_sha256', hold)
    return entered, release, calls


def test_snapshot_does_not_force_audit_and_first_use_shares_it(assets, tmp_path, monkeypatch):
    engine = Engine(tmp_path/'vault', assets)
    entered, release, calls = block_office(monkeypatch)
    try:
        before = engine.snapshot()['resources']
        assert before['pending'] and not before['ready'] and not calls
        with ThreadPoolExecutor(3) as threads:
            job = threads.submit(engine.status)
            try:
                assert entered.wait(5)
                first_use = threads.submit(engine.runtime._verify, 'libreoffice')
                creation = threads.submit(engine.create_project, '虚构事项', 'test-only-1234', remember=False)
                progress = creation.result(timeout=5)['resources']
                assert progress['components']['ner']['ready']
                assert progress['components']['libreoffice']['pending']
                assert not progress['ready'] and not first_use.done() and not job.done()
            finally:
                release.set()
            assert len(first_use.result(timeout=5)) == 129
            assert job.result(timeout=5)['ready']
        office = [(p, t) for p, t in calls if p.is_relative_to(assets/'libreoffice')]
        assert len(office) == len({p for p, _ in office}) == 129
        assert 1 <= len({t for _, t in office}) <= 4
        assert engine.snapshot()['resources']['ready']
    finally:
        engine.close()


@pytest.mark.parametrize('damage', ['tamper', 'delete', 'escape', 'unlisted_executable'])
def test_full_validation_rejects_damage_before_conversion(assets, tmp_path, monkeypatch, damage):
    def never_start(*args, **kwargs):
        pytest.fail('Unverified converter invoked')
    instance = runtime.Runtime(assets)
    assert instance.status()['ready']
    file = assets/'libreoffice/item-127'
    manifest = assets/'manifest.json'
    if damage == 'tamper':
        stat = file.stat()
        file.write_bytes(b'changed')
        os.utime(file, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    elif damage == 'delete':
        file.unlink()
    else:
        data = json.loads(manifest.read_text())
        if damage == 'escape':
            outside = tmp_path/'outside'
            outside.write_bytes(b'fixture')
            data['files']['libreoffice/../../outside'] = data['files']['libreoffice/item-127']
        else:
            del data['files'][soffice_candidates(assets)[0].relative_to(assets).as_posix()]
        manifest.write_text(json.dumps(data))
    # A fresh worker must read actual bytes even for a same-size, same-mtime change.
    fresh = runtime.Runtime(assets)
    monkeypatch.setattr(runtime.subprocess, 'Popen', never_start)
    report = fresh.status()
    assert not report['ready'] and not report['pending']
    assert not report['components']['libreoffice']['ready']
    assert report['components']['ocr']['ready']
    with pytest.raises(RedactorError) as exc:
        fresh.convert_office(tmp_path/'example.doc', tmp_path/'dest')
    assert exc.value.code in ('assets_invalid', 'office_missing')
    assert not instance.status(refresh=True)['ready']


def test_manifest_replaced_during_check_cannot_publish_success(assets, monkeypatch):
    instance = runtime.Runtime(assets)
    entered, release, _ = block_office(monkeypatch)
    with ThreadPoolExecutor(1) as thread:
        checking = thread.submit(instance._verify, 'libreoffice')
        try:
            assert entered.wait(5)
            manifest = assets/'manifest.json'
            manifest.write_text(manifest.read_text() + '\n')
        finally:
            release.set()
        with pytest.raises(RedactorError) as error:
            checking.result(timeout=5)
    assert error.value.code == 'assets_changed'
    assert not instance.resource_snapshot()['ready']
    assert instance.status(refresh=True)['ready']


@pytest.mark.parametrize('stop_early', [True, False])
def test_worker_responsive_while_checking_and_stops_pool(assets, tmp_path, monkeypatch, stop_early):
    entered, release, _ = block_office(monkeypatch)
    stopping = threading.Event()
    stop = runtime.Runtime.stop_checks
    def notice_stop(instance):
        stop(instance)
        stopping.set()
    monkeypatch.setattr(runtime.Runtime, 'stop_checks', notice_stop)
    inbox, outbox = queue.Queue(), queue.Queue()
    thread = threading.Thread(target=worker_main, args=(inbox, outbox, {
        'base_dir': tmp_path/'work', 'resources': assets}))
    thread.start()
    try:
        ready = outbox.get(timeout=5)
        assert ready['event'] == 'ready' and ready['resources']['pending']
        assert entered.wait(5)
        while True:
            progress = outbox.get(timeout=5)
            assert progress['event'] == 'resources' and progress['checking']
            if progress['resources']['components']['ner']['ready']:
                break
        inbox.put({'method': 'snapshot', 'id': 'observe'})
        state = outbox.get(timeout=5)
        assert state['id'] == 'observe' and state['value']['resources']['pending']
        if not stop_early:
            release.set()
            complete = outbox.get(timeout=5)
            while complete.get('checking'):
                complete = outbox.get(timeout=5)
            assert complete['event'] == 'resources' and complete['resources']['ready']
    finally:
        inbox.put(None)
        if stop_early:
            stopping.wait(5)
        release.set()
        thread.join(timeout=5)
    assert stopping.is_set() == stop_early
    assert not thread.is_alive()
    assert not any(t.name.startswith(('office-check', 'resource-warmup')) for t in threading.enumerate())


def test_ui_project_buttons_do_not_wait_for_office(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication
    from local_redactor.ui import MainWindow
    app = QApplication.instance() or QApplication([])
    class Bridge:
        messages = [{'event': 'ready', 'resources': {'ready': False, 'pending': True}}]
        def alive(self): return True
        def stop(self, graceful=False): pass
        def receive(self):
            events, self.messages = self.messages, []
            return events
    bridge = Bridge()
    window = MainWindow(bridge)
    window.timer.stop()
    try:
        window.poll()
        assert window.new_btn.isEnabled() and window.open_btn.isEnabled()
        assert not window.active and not window.pending
        assert '校验中' in window.resource_btn.text()
        window.active = {'id': 'original'}
        window.status_label.setText('正在处理虚构材料')
        bridge.messages = [{'event': 'resources', 'resources': {'ready': True}}]
        window.poll()
        assert window.active['id'] == 'original'
        assert window.status_label.text() == '正在处理虚构材料'
        assert '已就绪' in window.resource_btn.text()
    finally:
        window.active = None
        window.close()
        app.processEvents()
