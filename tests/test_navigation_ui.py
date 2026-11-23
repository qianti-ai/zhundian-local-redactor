"""Native navigation and usable review geometry, using synthetic state only."""
import copy
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QPushButton

from local_redactor.ui import MainWindow, STYLE
from test_ui import FakeBridge, sample_state


class NavigationBridge(FakeBridge):
    def __init__(self):
        super().__init__()
        self.restarts = 0

    def restart(self):
        self.restarts += 1


@pytest.fixture
def navigation_window():
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(STYLE)
    window = MainWindow(NavigationBridge())
    window.timer.stop()
    window.worker_ready = True
    window.sync_enabled()
    yield window
    window.active = None
    window.pending.clear()
    window.close()


def load_state(window, *, documents=True):
    state = sample_state()
    if not documents:
        state['documents'] = []
    window.state = state
    window.render_snapshot()
    return state


def assert_route(window, name):
    assert window.current_page == name
    assert window.page_stack.currentWidget() is getattr(window, name + '_page')


def test_initial_materials_and_closed_project_routes(navigation_window):
    window = navigation_window
    assert_route(window, 'materials')
    assert window.page_stack.count() == 3
    assert window.nav_materials.isEnabled()
    assert not window.nav_review.isEnabled()
    assert not window.nav_restore.isEnabled()
    window.nav_review.click()
    window.nav_restore.click()
    assert_route(window, 'materials')


def test_open_project_without_documents_allows_restore(navigation_window):
    window = navigation_window
    load_state(window, documents=False)
    assert_route(window, 'materials')
    assert not window.nav_review.isEnabled()
    assert window.nav_restore.isEnabled()
    window.nav_restore.click()
    assert_route(window, 'restore')
    assert window.restore_btn.isEnabled()
    assert not window.save_restore_btn.isEnabled()
    window.nav_materials.click()
    assert_route(window, 'materials')


@pytest.mark.parametrize('entry', ['button', 'double_click'])
def test_enter_review_and_return_preserve_selected_document(navigation_window, entry):
    window = navigation_window
    state = sample_state()
    second = copy.deepcopy(state['documents'][0])
    second.update(id='d2', name='另一份虚构材料.txt')
    second['segments'][0]['text'] = '第二份虚构合同正文。'
    second['findings'] = []
    state['documents'].append(second)
    window.state = state
    window.render_snapshot()
    assert_route(window, 'materials')
    window.files.setCurrentRow(1)
    assert window.current_id == 'd2'
    assert_route(window, 'materials')
    if entry == 'button':
        window.review_enter_btn.click()
    else:
        window.files.itemDoubleClicked.emit(window.files.item(1))
    assert_route(window, 'review')
    assert window.original_text.toPlainText() == '第二份虚构合同正文。'
    window.nav_materials.click()
    assert_route(window, 'materials')
    assert window.current_id == 'd2'
    assert window.files.currentItem().data(Qt.ItemDataRole.UserRole) == 'd2'
    window.nav_review.click()
    assert_route(window, 'review')
    assert window.selected_doc() is second
    assert window.original_text.toPlainText() == '第二份虚构合同正文。'


def test_restore_success_opens_dedicated_page(navigation_window):
    window = navigation_window
    load_state(window)
    window.navigate('review')
    restored = {'kind': 'text', 'text': '已还原的虚构内容', 'pages': [], 'issues': [], 'valid': True}
    window.handle_success({'method': 'restore'}, {'value': {'restored': restored}})
    assert_route(window, 'restore')
    assert window.restored == restored
    assert window.tabs.count() == 3
    assert window.restore_page.isAncestorOf(window.restore_views)
    assert not window.review_page.isAncestorOf(window.restore_views)
    assert window.save_restore_btn.isEnabled()
    window.nav_review.click()
    assert_route(window, 'review')
    assert window.restored == restored


def test_lock_success_clears_context_and_returns_materials(navigation_window):
    window = navigation_window
    load_state(window)
    window.credentials = ('synthetic-project.zdv', 'synthetic-test-password')
    window.restored = {'kind': 'text', 'text': '虚构还原内容', 'valid': True}
    window.navigate('restore')
    window.lock()
    assert window.bridge.sent[-1][0] == 'close'
    window.active = None
    window.handle_success({'method': 'close'}, {})
    assert_route(window, 'materials')
    assert window.current_id is None
    assert window.restored is None
    assert window.credentials is None
    assert window.state.get('documents') == []
    assert window.bridge.restarts == 1
    assert not window.nav_review.isEnabled()
    assert not window.nav_restore.isEnabled()


@pytest.mark.parametrize(('confirmed', 'valid', 'enabled'), [
    (False, None, False), (True, None, False),
    (False, True, False), (True, False, False), (True, True, True),
])
def test_export_requires_reviewed_valid_candidate(navigation_window, confirmed, valid, enabled):
    window = navigation_window
    state = load_state(window)
    doc = state['documents'][0]
    doc['confirmed'] = confirmed
    doc['candidate'] = None if valid is None else {'valid': valid, 'text': '虚构脱敏成果', 'pages': []}
    window.render_snapshot()
    assert window.export_btn.isEnabled() is enabled
    assert window.copy_btn.isEnabled() is enabled


@pytest.mark.parametrize('blocker', ['detection_pending', 'blocking_issue'])
def test_unresolved_document_cannot_confirm_generate_or_export(navigation_window, blocker):
    window = navigation_window
    state = load_state(window)
    doc = state['documents'][0]
    doc['confirmed'] = True
    doc['candidate'] = {'valid': True, 'text': '旧版虚构脱敏成果', 'pages': []}
    if blocker == 'detection_pending':
        doc['needs_detection'] = True
    else:
        doc['issues'] = [{'code': 'synthetic_blocker', 'message': '虚构未处理对象', 'blocking': True}]
    window.render_snapshot()
    for control in (window.confirm_btn, window.generate_btn, window.export_btn, window.copy_btn):
        assert not control.isEnabled()


def test_review_layout_fits_laptop_and_keeps_document_area(navigation_window, tmp_path):
    window = navigation_window
    page = tmp_path / 'synthetic-page.png'
    Image.new('RGB', (1200, 1700), 'white').save(page)
    state = sample_state()
    doc = state['documents'][0]
    doc.update(kind='pdf', confirmed=True, pages=[{'path': str(page)}])
    doc['candidate'] = {'valid': True, 'text': '虚构脱敏内容', 'pages': doc['pages']}
    window.state = state
    window.render_snapshot()
    window.navigate('review')
    window.tabs.setCurrentIndex(0)
    window.resize(1366, 768)
    window.show()
    QApplication.processEvents()
    assert window.width() <= 1366 and window.height() <= 768
    assert 54 <= window.header_host.height() <= 60
    assert window.center_panel.width() >= window.width() * .9
    for pane in (window.original_page, window.result_page):
        assert pane.canvas.viewport().width() >= 450
        assert pane.canvas.viewport().height() >= 430
    toolbar = window.review_toolbar
    buttons = [button for button in toolbar.findChildren(QPushButton) if button.isVisible()]
    assert buttons
    rectangles = []
    for button in buttons:
        rectangle = button.rect()
        rectangle.moveTopLeft(button.mapTo(toolbar, QPoint(0, 0)))
        assert toolbar.rect().contains(rectangle), button.text()
        assert all(not rectangle.intersects(other) for other in rectangles), button.text()
        rectangles.append(rectangle)


def test_header_displays_real_brand_image(navigation_window):
    pixmap = navigation_window.logo_label.pixmap()
    assert pixmap is not None and not pixmap.isNull()
    assert pixmap.width() >= 24 and pixmap.height() >= 16
    assert not navigation_window.logo_label.text().strip()
