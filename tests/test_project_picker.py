"""Local-only, synthetic project list, credential and async hand-off tests."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox

from local_redactor.project_picker import ProjectPicker
from local_redactor.ui import CredentialDialog, MainWindow, STYLE


@pytest.fixture(scope='module')
def app():
    app = QApplication.instance() or QApplication([])
    previous = app.styleSheet()
    app.setStyleSheet(STYLE)
    yield app
    app.setStyleSheet(previous)


@pytest.fixture
def history(tmp_path):
    records = []
    for letter, name, count, used in [
        ('d', '', None, 1000), ('a', '虚构合同 ABC', 10, 1002),
        ('c', '', None, 1001), ('b', '虚构合同 ABC', 2, 1003),
    ]:
        records.append(dict(name=name, code=letter*32, path=str(tmp_path/(letter*32)/'project.zdv'),
                            project_id='a'*32 if name else '', count=count, remember=letter!='d',
                            last_used=used))
    return dict(items=records, unavailable=False)


def test_filter_sort_local_names_directory_and_original_tokens(app, history):
    dialog = ProjectPicker(None, history)
    dialog.resize(540, 360)
    dialog.show()
    app.processEvents()
    try:
        assert dialog.table.item(0, 0).text() == '虚构合同 ABC（备份副本）'
        assert dialog.table.item(1, 0).text() == '虚构合同 ABC'
        assert dialog.table.item(2, 0).text() == '旧事项'
        assert dialog.table.item(3, 0).text() == '未记名事项'
        assert dialog.table.item(2, 1).text() == '—'
        assert dialog.table.item(3, 3).text() == 'd'*12
        assert dialog.table.horizontalScrollBar().maximum() == 0
        for query in ['  abc ', 'A'*12, '〔机构_'+'a'*12+'_0001〕']:
            dialog.search.setText(query)
            assert len(dialog.rows) == 2
        dialog.table.horizontalHeader().setSortIndicator(1, Qt.SortOrder.DescendingOrder)
        assert [r['count'] for r in dialog.rows] == [10, 2]
        dialog.table.horizontalHeader().setSortIndicator(2, Qt.SortOrder.AscendingOrder)
        assert [r['last_used'] for r in dialog.rows] == [1002, 1003]
        dialog.search.setText('无此名称')
        assert not dialog.open_button.isEnabled() and dialog.empty.isVisible()
        dialog.choose()
        assert dialog.selection is None
        dialog.search.setText('B'*12)
        assert len(dialog.rows) == 1
        QTest.keyClick(dialog.search, Qt.Key.Key_Return)
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert dialog.selection['code'] == 'b'*32
    finally:
        dialog.close()


@pytest.mark.parametrize('keyboard', [True, False])
def test_keyboard_and_double_click_select_the_visible_row(app, history, keyboard):
    dialog = ProjectPicker(None, history)
    dialog.show()
    app.processEvents()
    try:
        dialog.search.setText('虚构')
        dialog.table.setFocus()
        QTest.keyClick(dialog.table, Qt.Key.Key_Down)
        if keyboard:
            QTest.keyClick(dialog.table, Qt.Key.Key_Return)
        else:
            point = dialog.table.visualItemRect(dialog.table.item(1, 0)).center()
            QTest.mouseClick(dialog.table.viewport(), Qt.MouseButton.LeftButton, pos=point)
            QTest.mouseDClick(dialog.table.viewport(), Qt.MouseButton.LeftButton, pos=point)
            # Qt emits the double-click press only. Release it before other hover tests.
            QTest.mouseRelease(dialog.table.viewport(), Qt.MouseButton.LeftButton, pos=point)
        assert dialog.selection['code'] == 'a'*32
    finally:
        dialog.close()


def test_browse_works_when_empty_or_unavailable_and_retains_optout(app, history, monkeypatch):
    path = history['items'][0]['path']
    for data, chosen in [(dict(items=[], unavailable=True), 'fixture.zdbackup'), (history, path)]:
        picker = ProjectPicker(None, data)
        if not data['items']:
            assert not picker.open_button.isEnabled() and picker.browse.isEnabled()
            assert '无法读取' in picker.note.text()
        monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *_: ('', ''))
        picker.browse.click()
        assert picker.selection is None
        monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *_: (chosen, ''))
        picker.browse.click()
        assert picker.selection['path'] == chosen
        assert picker.selection['remember'] == (chosen != path)


class Bridge:
    def __init__(self):
        self.sent = []
        self.events = []

    def send(self, method, args, kwargs):
        self.sent.append((method, args, kwargs))
        return str(len(self.sent))

    def receive(self):
        result, self.events = self.events, []
        return result

    def alive(self):
        return True

    def stop(self, graceful=False):
        pass


@pytest.fixture
def window(app):
    w = MainWindow(Bridge())
    w.timer.stop()
    w.worker_ready = True
    w.state = {'project': {'name': '当前虚构事项', 'id': 'existing', 'path': 'old/project.zdv'},
               'entities': [], 'documents': []}
    w.credentials = ('old/project.zdv', 'old-password')
    w.render_snapshot()
    yield w
    w.active = None
    w.close()


@pytest.mark.parametrize('cancel', ['picker', 'password', 'none'])
def test_list_is_async_and_never_switches_until_unlock(window, history, monkeypatch, cancel):
    def choose(picker):
        if cancel != 'picker':
            picker.search.setText('dddd')
            picker.choose()
        return picker.result()

    def unlock(prompt):
        assert not prompt.remember.isChecked()
        prompt.password.setText('fictional-password')
        return QDialog.DialogCode.Rejected if cancel == 'password' else QDialog.DialogCode.Accepted

    monkeypatch.setattr(ProjectPicker, 'exec', choose)
    monkeypatch.setattr(CredentialDialog, 'exec', unlock)
    window.open_btn.click()
    window.open_project()
    assert window.bridge.sent == [('list_projects', [], {})]
    window.bridge.events = [dict(event='result', id='1', ok=True, value=history)]
    window.poll()
    if cancel == 'none':
        assert window.bridge.sent[-1] == ('open_project', [history['items'][0]['path'], 'fictional-password'],
                                         {'remember': False})
        monkeypatch.setattr(QMessageBox, 'warning', lambda *_: None)
        window.bridge.events = [dict(event='result', id='2', ok=False, code='unlock',
                                     message='解锁失败', snapshot=window.state)]
        window.poll()
        assert window.last_failed is None and window.retry_btn.isHidden()
    else:
        assert len(window.bridge.sent) == 1
    assert window.state['project']['id'] == 'existing'
    assert window.credentials == ('old/project.zdv', 'old-password')
    assert window.open_btn.isEnabled()


def test_create_default_optout_and_warning(window, monkeypatch):
    def create(prompt):
        assert prompt.remember.isChecked()
        prompt.remember.setChecked(False)
        prompt.name.setText('虚构项目')
        prompt.password.setText('fictional-password')
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(CredentialDialog, 'exec', create)
    window.new_btn.click()
    assert window.bridge.sent[-1] == ('create_project', ['虚构项目', 'fictional-password'],
                                     {'profile': 'general', 'remember': False})
    window.state['project']['history_warning'] = '本机未能记住名称'
    window.bridge.events = [dict(event='result', id='1', ok=True, snapshot=window.state)]
    window.poll()
    assert '未能记住名称' in window.status_label.text()


def test_auto_reopen_respects_previous_choice(window):
    window.reopen = window.credentials
    window.worker_ready = False
    window.bridge.events = [dict(event='ready', resources={})]
    window.poll()
    assert window.bridge.sent == [('open_project', list(window.credentials), {'remember': None})]
