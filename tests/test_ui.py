"""Native GUI state tests and the local worker protocol; never uses client documents."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import queue
import threading
import time
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QDialog

from local_redactor.ui import MainWindow, CredentialDialog, SheetModel, STYLE
from local_redactor.worker import worker_main, METHODS, ProcessBridge, WindowsJob


@pytest.fixture(scope='module')
def app():
    instance = QApplication.instance() or QApplication([])
    instance.setStyleSheet(STYLE)
    return instance


class FakeBridge:
    def __init__(self):
        self.sent = []
        self.stopped = False
    def send(self, method, args=None, kwargs=None):
        self.sent.append((method, args, kwargs))
        return str(len(self.sent))
    def receive(self):
        return []
    def alive(self):
        return True
    def stop(self, graceful=False):
        self.stopped = True


@pytest.fixture
def window(app):
    bridge = FakeBridge()
    item = MainWindow(bridge)
    item.worker_ready = True
    item.timer.stop()
    yield item
    item.active = None
    item.close()


def sample_state():
    return {
        'project': {'id': 'p1', 'name': '虚构采购审查', 'revision': 2, 'path': 'project.zdv'},
        'entities': [{'id': 'e1', 'kind': 'person', 'original': '张三', 'token': '〔人物_P1_001〕'}],
        'documents': [{
            'id': 'd1', 'name': '虚构材料.txt', 'kind': 'text', 'status': 'review',
            'confirmed': False, 'pages': [], 'issues': [],
            'segments': [{'id': 's1', 'text': '😀原告张三请求履行合同。', 'location': {}}],
            'findings': [{'id': 'f1', 'segment_id': 's1', 'start': 3, 'end': 5,
                          'original': '张三', 'kind': 'person', 'entity_id': 'e1', 'enabled': True}],
            'candidate': None,
        }],
        'resources': {'ready': False, 'components': {'ner': {'ready': False}}},
    }


def test_empty_workbench_disables_processing(window):
    window.sync_enabled()
    assert window.new_btn.isEnabled()
    assert not window.import_btn.isEnabled()
    assert not window.export_btn.isEnabled()
    assert not window.save_restore_btn.isEnabled()


def test_review_enables_actual_candidate_only(window):
    window.state = sample_state()
    window.render_snapshot()
    assert window.current_id == 'd1'
    assert window.findings.rowCount() == 1
    assert not window.generate_btn.isEnabled()
    assert not window.export_btn.isEnabled()
    selections = window.original_text.extraSelections()
    assert len(selections) == 1
    assert selections[0].cursor.selectedText() == '张三'
    doc = window.state['documents'][0]
    doc['confirmed'] = True
    doc['candidate'] = {'text': '😀原告〔人物_P1_001〕请求履行合同。', 'valid': True, 'pages': [], 'issues': []}
    window.render_snapshot()
    assert window.generate_btn.isEnabled()
    assert window.export_btn.isEnabled()
    assert window.copy_btn.isEnabled()
    doc['candidate']['valid'] = False
    window.render_snapshot()
    assert not window.export_btn.isEnabled()
    assert not window.copy_btn.isEnabled()


def test_checkbox_uses_finding_identity(window):
    window.state = sample_state()
    window.render_snapshot()
    window.findings.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
    method, args, _ = window.bridge.sent[-1]
    assert method == 'update_review'
    assert args == ['d1', {'finding_id': 'f1', 'enabled': False}]


def test_sparse_sheet_preview_does_not_truncate(app):
    model = SheetModel()
    model.load([
        {'text': '张三', 'location': {'cell': 'A2'}},
        {'text': '隐藏工作表内容', 'location': {'cell': 'ZZ50001'}},
    ])
    assert model.rowCount() == 50001
    assert model.columnCount() == 702
    assert model.data(model.index(50000, 701)) == '隐藏工作表内容'
    assert model.headerData(701, Qt.Orientation.Horizontal) == 'ZZ'


def test_password_confirmation(app):
    dialog = CredentialDialog(creating=True)
    dialog.name.setText('虚构事项')
    dialog.password.setText('correct-password')
    dialog.confirm.setText('different-password')
    dialog.validate()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert '不一致' in dialog.error.text()
    dialog.confirm.setText('correct-password')
    dialog.validate()
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_worker_dispatch_whitelist_and_error_privacy():
    class FakeEngine:
        def __init__(self, **kwargs):
            pass
        def status(self):
            return {'ready': True}
        def snapshot(self):
            return {'project': None}
        def import_file(self, path):
            raise RuntimeError('secret client text should never leave exception')
        def close(self):
            pass
    inbox, outbox = queue.Queue(), queue.Queue()
    thread = threading.Thread(target=worker_main, args=(inbox, outbox, {}, FakeEngine))
    thread.start()
    assert outbox.get(timeout=2)['event'] == 'ready'
    inbox.put({'id': 'a', 'method': 'status'})
    assert outbox.get(timeout=2)['value'] == {'ready': True}
    inbox.put({'id': 'b', 'method': '__getattribute__', 'args': ['__class__']})
    assert outbox.get(timeout=2)['ok'] is False
    inbox.put({'id': 'c', 'method': 'import_file', 'args': ['synthetic.txt']})
    failure = outbox.get(timeout=2)
    assert failure['ok'] is False
    assert 'secret client text' not in str(failure)
    assert 'import_text' in METHODS
    inbox.put(None)
    thread.join(timeout=2)
    assert not thread.is_alive()


def wait_message(bridge, predicate, timeout=20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for message in bridge.receive():
            if predicate(message):
                return message
        time.sleep(.03)
    raise AssertionError('Local worker did not finish within the test deadline')


def test_real_spawned_worker_project_lifecycle(tmp_path):
    bridge = ProcessBridge(base_dir=tmp_path/'vaults', resources=tmp_path/'resources')
    try:
        ready = wait_message(bridge, lambda x: x.get('event') in ('ready', 'fatal'))
        assert ready['event'] == 'ready'
        ident = bridge.send('create_project', ['虚构离线事项', 'local-test-password'])
        created = wait_message(bridge, lambda x: x.get('id') == ident)
        assert created['ok'] is True
        path = created['snapshot']['project']['path']
        ident = bridge.send('close')
        assert wait_message(bridge, lambda x: x.get('id') == ident)['ok']
        ident = bridge.send('open_project', [path, 'local-test-password'])
        opened = wait_message(bridge, lambda x: x.get('id') == ident)
        assert opened['ok']
        assert opened['snapshot']['project']['name'] == '虚构离线事项'
    finally:
        bridge.stop(graceful=True)


@pytest.mark.skipif(os.name != 'nt', reason='Windows job object coverage')
def test_job_close_terminates_descendant_process():
    import subprocess
    import sys
    import ctypes
    from ctypes import wintypes
    code = 'import sys,subprocess,time;sys.stdin.readline();p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(60)"]);print(p.pid,flush=True);time.sleep(60)'
    process = subprocess.Popen([sys.executable, '-c', code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               text=True, creationflags=0x08000000)
    job = None
    child_handle = None
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    api.OpenProcess.restype = wintypes.HANDLE
    api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    api.WaitForSingleObject.restype = wintypes.DWORD
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    try:
        job = WindowsJob(process.pid)
        process.stdin.write('\n')
        process.stdin.flush()
        child_pid = int(process.stdout.readline().strip())
        child_handle = api.OpenProcess(0x00100000, False, child_pid)
        assert child_handle
        job.close()
        process.wait(timeout=5)
        assert api.WaitForSingleObject(child_handle, 5000) == 0
    finally:
        if job:
            job.close()
        if child_handle:
            api.CloseHandle(child_handle)
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        process.stdin.close()
        process.stdout.close()
