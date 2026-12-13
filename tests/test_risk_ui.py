"""User-visible safety decisions, synthetic data and fake local worker only."""
import copy

from test_ui import app, sample_state, window
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QMessageBox
from PIL import Image

from local_redactor.ui import CredentialDialog, ResegmentDialog


def risk_doc(window):
    state = sample_state()
    state['policy'] = {'profile': 'contract'}
    state['resources']['has'] = {'ready': True}
    doc = state['documents'][0]
    doc.update(confirmed=True, candidate={'valid': True, 'text': '示例'}, risks=[
        {'id':'r1', 'level':'medium', 'reason':'存在疑似简称', 'source':'alias',
         'original':'张三', 'segment_id':'s1', 'start':3, 'end':5,
         'action_label':'关联简称', 'decision':'pending'},
        {'id':'r2', 'level':'high', 'reason':'核对标记', 'source':'rule',
         'original':'张三', 'finding_id':'f1', 'decision':'pending'},
        {'id':'r3', 'level':'high', 'reason':'核对另一处', 'source':'has',
         'original':'合同', 'segment_id':'s1', 'start':9, 'end':11, 'decision':'pending'},
    ])
    window.state = state
    window.render_snapshot()
    window.navigate('review')
    return doc


def test_high_risk_gate_and_cross_file_review(window):
    doc = risk_doc(window)
    extra = copy.deepcopy(doc)
    extra.update(id='d2', risks=[{**extra['risks'][1], 'id':'r4'}])
    window.state['documents'].append(extra)
    window.render_snapshot()
    assert not window.confirm_btn.isEnabled()
    assert not window.export_btn.isEnabled()
    assert not window.copy_btn.isEnabled()
    window.risk_toggle.click()
    panel = window.risks
    assert window.inspector_tabs.currentWidget() == panel
    assert panel.items.count() == 3 and '高风险' in panel.items.item(0).text()
    assert window.original_text.textCursor().selectedText() == '张三'
    panel.next.click()
    assert window.original_text.textCursor().selectedText() == '合同'
    panel.next.click()
    assert window.current_id == 'd2' and panel._current() == ('d2', 'r4')
    panel.previous.click()
    assert window.current_id == 'd1' and panel._current() == ('d1', 'r3')
    doc['risks'][1]['decision'] = 'mask'
    doc['risks'][2]['decision'] = 'keep'
    window.render_snapshot()
    assert window.confirm_btn.isEnabled()
    assert window.export_btn.isEnabled()
    assert panel.items.count() == 1
    panel.items.setCurrentRow(0)
    assert panel.mask.text() == '关联简称'
    panel.only_open.setChecked(False)
    assert panel.items.count() == 3
    panel.items.setCurrentRow(1)
    panel.reset.click()
    assert window.bridge.sent[-1][:2] == ('update_review', ['d1', {
        'risk_decision': {'ids': ['r2'], 'decision': 'pending'}}])


def test_risk_batch_keep_explicit_and_local(window, monkeypatch):
    risk_doc(window)
    window.open_risks()
    panel = window.risks
    for i in (0, 1):
        panel.items.item(i).setCheckState(Qt.CheckState.Checked)
    panel.items.setCurrentRow(2)
    assert '2' in panel.hint.text()
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.No)
    panel.keep.click()
    assert not window.bridge.sent
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.Yes)
    panel.keep.click()
    assert window.bridge.sent[-1][:2] == ('update_review', ['d1', {
        'risk_decision': {'ids': ['r2', 'r3'], 'decision': 'keep'}}])
    assert not panel.mask.isEnabled()


def test_select_same_source_does_not_include_other_risks_or_files(window):
    doc = risk_doc(window)
    doc['risks'].append({**doc['risks'][1], 'id':'r4'})
    copy_doc = copy.deepcopy(doc)
    copy_doc['id'] = 'd2'
    window.state['documents'].append(copy_doc)
    window.render_snapshot()
    window.open_risks()
    panel = window.risks
    panel.select_similar.click()
    assert panel.checked == {('d1','r2'), ('d1','r4')}
    panel.select_similar.click()
    assert not panel.checked
    window.step_risk(-1)
    assert window.current_id == 'd2' and panel._current() == ('d2','r1')


def test_change_project_profile(window, monkeypatch):
    dialog = CredentialDialog()
    assert dialog.profile.count() == 6 and dialog.profile.currentData() == 'general'
    risk_doc(window)
    assert window.profile.currentData() == 'contract'
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.Yes)
    window.profile.setCurrentIndex(window.profile.findData('finance'))
    window.profile.activated.emit(window.profile.currentIndex())
    assert window.bridge.sent[-1][:2] == ('update_review', ['d1', {'policy': {'profile': 'finance'}}])


def test_optional_local_enhancement_sends_worker_command_and_shows_progress(window):
    risk_doc(window)
    window.enhance_btn.click()
    assert window.bridge.sent[-1][:2] == ('enhance', ['d1'])
    window.bridge.receive = lambda: [
        {'event':'progress', 'id':window.active['id'], 'done':2, 'total':8, 'message':'正在复查'},
        {'event':'progress', 'id':'outdated', 'done':7, 'total':8, 'message':'错误进度'}]
    window.poll()
    assert window.progress.maximum() == 8 and window.progress.value() == 2
    assert '2/8' in window.status_label.text()


def test_incomplete_enhancement_can_return_to_standard_even_when_pack_missing(window, monkeypatch):
    doc = risk_doc(window)
    doc.update(risks=[], enhancement={'status':'incomplete','processed':3,'total':9})
    window.state['resources'].pop('has')
    window.render_snapshot()
    assert not window.export_btn.isEnabled() and not window.enhance_btn.isEnabled()
    assert '3/9' in window.issue_label.text()
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.Yes)
    window.discard_enhancement.trigger()
    assert window.bridge.sent[-1][:2] == ('update_review', ['d1', {'discard_enhancement': True}])


def test_direct_word_selection_and_split_on_scanned_page(window, app, tmp_path, monkeypatch):
    doc = risk_doc(window)
    page = tmp_path / 'page.png'
    Image.new('RGB', (220, 40), 'white').save(page)
    doc.update(kind='pdf', pages=[{'path': str(page)}], findings=[], risks=[], segments=[
        {'id':'s1', 'text':'甲方星海大学明珠公司',
         'location':{'page':0, 'ocr':True, 'bbox':[0,0,200,32],
                     'char_boxes':[[20*i,0,20*i+20,32] for i in range(10)]}}])
    window.render_snapshot()

    def accept_selection(dialog):
        assert dialog.original == '星海大学明珠公司'
        dialog.editor.setPlainText('星海大学\n明珠公司')
        dialog.kind_picker.setCurrentIndex(dialog.kind_picker.findData('organization'))
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ResegmentDialog, 'exec', accept_selection)
    window.frame_btn.click()
    window.word_select_btn.click()
    assert not window.frame_btn.isChecked() and window.original_page.canvas.draw_mode
    window.show()
    app.processEvents()
    canvas = window.original_page.canvas
    first, last = canvas.mapFromScene(40, 15), canvas.mapFromScene(200, 15)
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=first)
    QTest.mouseMove(canvas.viewport(), last)
    QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=last)
    assert not window.original_page.canvas.draw_mode
    assert window.bridge.sent[-1][:2] == ('update_review', ['d1', {'add_many':[
        {'segment_id':'s1','start':2,'end':6,'kind':'organization'},
        {'segment_id':'s1','start':6,'end':10,'kind':'organization'}]}])


def test_unmapped_page_drag_does_not_turn_into_image_mask(window, tmp_path):
    doc = risk_doc(window)
    page = tmp_path / 'blank.png'
    Image.new('RGB', (220, 40), 'white').save(page)
    doc.update(kind='image', pages=[{'path': str(page)}])
    window.render_snapshot()
    window.word_select_btn.click()
    window.original_page.canvas.region_selected.emit([35,0,180,30])
    assert not window.bridge.sent and '未定位' in window.status_label.text()


def test_code_region_risk_visits_overlay(window, tmp_path):
    doc = risk_doc(window)
    page = tmp_path / 'blank.png'
    Image.new('RGB', (220, 180), 'white').save(page)
    doc.update(kind='image', pages=[{'path':str(page)}],
               risks=[{'id':'q', 'level':'high', 'reason':'二维码', 'source':'visual',
                       'region_id':'qr1', 'decision':'pending'}],
               visual_regions=[{'id':'qr1','kind':'qr','page':0,'bbox':[0,0,30,30],'enabled':False}])
    window.render_snapshot()
    window.open_risks()
    assert '二维码' in window.visual_regions.item(0).text()
    assert window.tabs.currentIndex() == 0 and window.original_page.canvas.mark_items
    window.risks.mask.click()
    assert window.bridge.sent[-1][1][1] == {'risk_decision': {'ids':['q'], 'decision':'mask'}}
