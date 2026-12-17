"""Synthetic worker replies exercise real window-close and batch actions."""
from copy import deepcopy
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from local_redactor.ui import MainWindow
from test_ui import FakeBridge, sample_state


class ReplayBridge(FakeBridge):
    alive_now = True

    def receive(self):
        events, self.events = getattr(self, 'events', []), []
        return events

    def alive(self):
        return self.alive_now


@pytest.fixture
def desk(monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(ReplayBridge())
    window.timer.stop()
    window.worker_ready = True
    window.state = sample_state()
    window.credentials = ('synthetic/project.zdv', 'test-password')
    window.render_snapshot()
    window.navigate('review')
    window.show()
    app.processEvents()
    monkeypatch.setattr(QMessageBox, 'warning', lambda *_: None)
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.Yes)
    yield window
    window.active = window.credentials = None
    window.pending.clear()
    window.close()
    window.deleteLater()


def reply(desk, ok=True):
    desk.bridge.events = [dict(event='result', id=desk.active['id'], ok=ok,
                               snapshot=deepcopy(desk.state))]
    desk.poll()


def test_close_waits_for_last_edit_and_position_once(desk):
    desk.review({'finding_id': 'f1', 'enabled': False})
    assert not desk.close() and not desk.close()
    assert not desk.bridge.stopped and desk.isVisible()
    reply(desk)
    assert [m for m, *_ in desk.bridge.sent] == ['update_review', 'save_position']
    assert not desk.close() and not desk.bridge.stopped
    # A success acknowledgment without an updated position must not loop.
    reply(desk)
    assert len(desk.bridge.sent) == 2 and desk.bridge.stopped and not desk.isVisible()


def test_close_waits_for_confirmation_and_chained_preview(desk):
    desk.confirm_preview()
    assert not desk.close()
    desk.selected_doc()['confirmed'] = True
    reply(desk)
    assert desk.active['method'] == 'generate' and not desk.bridge.stopped
    desk.selected_doc()['candidate'] = dict(valid=True, text='虚构成果', pages=[])
    reply(desk)
    assert desk.active['method'] == 'save_position' and not desk.bridge.stopped
    reply(desk)
    assert desk.bridge.stopped


@pytest.mark.parametrize('failure', ['update_review', 'save_position', 'blocked_preview', 'fatal', 'crash'])
def test_save_failure_aborts_close_and_leaves_window_usable(desk, failure):
    if failure == 'blocked_preview':
        desk.generate()
    elif failure != 'save_position':
        desk.review({'finding_id': 'f1', 'enabled': False})
    assert not desk.close()
    if failure == 'blocked_preview':
        desk.selected_doc()['candidate'] = dict(valid=False, issues=[{'message': '测试异常'}])
        reply(desk)
    elif failure == 'fatal':
        desk.bridge.events = [dict(event='fatal')]
        desk.poll()
    elif failure == 'crash':
        desk.bridge.alive_now = False
        desk.poll()
    else:
        assert desk.active['method'] == failure
        reply(desk, ok=False)
    assert desk.isVisible() and desk.centralWidget().isEnabled()
    assert not desk.bridge.stopped and not desk.active


def test_batch_recognition_skips_completed_and_in_progress_reviews(desk):
    original = desk.selected_doc()
    original.update(confirmed=True, needs_detection=False, status='ready')
    for i, pending in enumerate([True, False, True], 2):
        doc = deepcopy(original)
        doc.update(id=f'd{i}', confirmed=False, needs_detection=pending)
        desk.state['documents'].append(doc)
    desk.render_snapshot()
    assert desk.detect_all_btn.isEnabled()
    desk.detect_all_btn.click()
    assert desk.active['args'] == ['d2']
    assert [item['args'] for item in desk.pending] == [['d4']]
    for doc in desk.state['documents']:
        doc['needs_detection'] = False
    reply(desk)
    reply(desk)
    assert not desk.detect_all_btn.isEnabled()
    desk.detect_all()
    assert [args for method, args, _ in desk.bridge.sent if method == 'detect'] == [['d2'], ['d4']]
