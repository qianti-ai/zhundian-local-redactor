"""Correct a merged detector span without guessing source positions."""
import copy
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication,QDialog
from local_redactor.ui import MainWindow,ResegmentDialog,resegment_parts,SheetModel
from test_ui import FakeBridge,sample_state


@pytest.fixture
def resegment_window():
    app=QApplication.instance() or QApplication([])
    window=MainWindow(FakeBridge());window.timer.stop();window.worker_ready=True
    state=sample_state();doc=state['documents'][0]
    text='示例理工大学星海知库'
    doc['segments']=[{'id':'s1','text':text,'location':{}}]
    doc['findings']=[{'id':'f1','segment_id':'s1','start':0,'end':len(text),'original':text,'kind':'organization','entity_id':'e1','enabled':False}]
    state['entities'][0].update(original=text,kind='organization')
    window.state=state;window.render_snapshot();window.select_review_finding('f1')
    yield window
    window.active=None;window.pending.clear();window.close()


@pytest.mark.parametrize(('original','edited','expected'),[
    ('示例理工大学星海知库','示例理工大学\n星海知库',[(0,6),(6,10)]),
    ('示例理工大学与星海知库','示例理工大学\n星海知库',[(0,6),(7,11)]),
    ('甲甲','甲\n甲',[(0,1),(1,2)]),
    ('甲乙甲','甲\n甲',[(0,1),(2,3)]),
])
def test_literal_unique_parts(original,edited,expected):
    parts=resegment_parts(original,edited,'organization')
    assert [(part['start'],part['end']) for part in parts]==expected
    assert all(part['kind']=='organization' for part in parts)


@pytest.mark.parametrize('original,edited',[
    ('甲与甲','甲'),('示例理工大学星海知库','星海知库\n示例理工大学'),
    ('示例理工大学星海知库','示例理工大学\n中国知识网'),('示例理工大学星海知库',' \n'),
])
def test_invalid_or_ambiguous_parts_are_rejected(original,edited):
    with pytest.raises(ValueError):resegment_parts(original,edited,'organization')


def test_dialog_preview_and_disabled_original_can_be_replaced(resegment_window,monkeypatch):
    window=resegment_window
    def accept_split(dialog):
        assert dialog.source_label.textFormat()==Qt.TextFormat.PlainText
        assert dialog.editor.toPlainText()=='示例理工大学星海知库'
        assert dialog.kind_picker.currentData()=='organization'
        dialog.editor.setPlainText('示例理工大学\n星海知库')
        assert dialog.preview.rowCount()==2 and dialog.apply_btn.isEnabled()
        dialog.validate();return dialog.result()
    monkeypatch.setattr(ResegmentDialog,'exec',accept_split)
    assert window.resegment_btn.isEnabled()
    window.resegment_btn.click()
    assert window.bridge.sent[-1][:2]==('update_review',['d1',{'replace_finding':{'finding_id':'f1','parts':[
        {'start':0,'end':6,'kind':'organization'},{'start':6,'end':10,'kind':'organization'}]}}])


def test_reselect_locates_text_and_superseded_cannot_be_restored(resegment_window):
    window=resegment_window;window.reselect_btn.click()
    assert window.tabs.currentIndex()==1
    assert window.original_text.textCursor().selectedText()=='示例理工大学星海知库'
    assert '重新拖选' in window.status_label.text()
    doc=window.selected_doc();doc['findings'][0]['superseded']=True
    window.render_snapshot();window.select_review_finding('f1')
    assert '已重标' in window.findings.item(0,1).text()
    assert not window.toggle_here_btn.isEnabled() and not window.resegment_btn.isEnabled()
    assert not (window.findings.item(0,0).flags() & Qt.ItemFlag.ItemIsUserCheckable)
    window.toggle_finding_scope('here',True)
    assert not window.bridge.sent


def test_replacement_selects_first_new_part_and_success_is_specific(resegment_window):
    window=resegment_window;doc=window.selected_doc();old=doc['findings'][0]
    old.update(superseded=True,superseded_by=['new1','new2'])
    doc['findings'].append({**old,'id':'new1','original':'示例理工大学','start':0,'end':6,'enabled':True,'superseded':False,'replaces_finding_id':'f1'})
    window.handle_success({'method':'update_review','args':['d1',{'replace_finding':{'finding_id':'f1','parts':[]}}],'context':{'review_view':1}}, {})
    assert window.selected_finding_id=='new1' and window.tabs.currentIndex()==1
    assert '拆分 / 修正已保存' in window.status_label.text()
    window.handle_success({'method':'update_review','args':['d1',{'finding_id':'new1','enabled':False}]},{})
    assert '取消已保存' in window.status_label.text() and '重新选词' in window.status_label.text()


def test_disabled_sheet_finding_has_no_background(resegment_window):
    model=SheetModel();model.load([{'text':'示例理工大学','location':{'cell':'A1'}}])
    model.set_review_cells({(0,0):[{'id':'f','enabled':False,'original':'示例理工大学'}]})
    assert model.data(model.index(0,0),Qt.ItemDataRole.BackgroundRole) is None
