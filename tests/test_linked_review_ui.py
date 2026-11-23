"""Linked review behavior, using synthetic text, pages and entity IDs only."""
import copy
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from local_redactor.ui import MainWindow,STYLE
from test_ui import FakeBridge,sample_state


@pytest.fixture
def linked_window(tmp_path):
    app=QApplication.instance() or QApplication([]);app.setStyleSheet(STYLE)
    window=MainWindow(FakeBridge());window.worker_ready=True;window.timer.stop()
    state=sample_state();doc=state['documents'][0]
    page=tmp_path/'page.png';Image.new('RGB',(900,1400),'white').save(page)
    doc.update(kind='pdf',metadata={'preview_location_version':1},pages=[{'path':str(page)},{'path':str(page)}])
    doc['segments'][0]['location']={'page':0,'bbox':[80,100,700,140]}
    doc['segments'] += [{'id':'s2','text':'张三另行支付。','location':{'page':1,'bbox':[80,400,700,440]}},
                        {'id':'s3','text':'张三独立合同。','location':{'page':0,'bbox':[80,700,700,740]}}]
    doc['findings'] += [{'id':'f2','segment_id':'s2','start':0,'end':2,'original':'张三','kind':'person','entity_id':'e1','enabled':False},
                       {'id':'f3','segment_id':'s3','start':0,'end':2,'original':'张三','kind':'person','entity_id':'e2','enabled':True}]
    state['entities'][0]['group_id']='g'
    state['entities'].append({'id':'e2','original':'张三','kind':'person','token':'〔人物_P1_002〕','group_id':'g'})
    second=copy.deepcopy(doc);second['id']='d2';second['name']='另一份虚构材料.pdf'
    second['findings']=[{**doc['findings'][0],'id':'f4'}];state['documents'].append(second)
    window.state=state;window.render_snapshot();window.navigate('review')
    window.resize(1366,768);window.show();app.processEvents()
    yield window
    window.active=None;window.pending.clear();window.close()


def test_original_marks_include_disabled_and_text_utf16(linked_window):
    window=linked_window
    assert window.tabs.tabText(0)=='原文档复核'
    assert {f['id'] for f in window.original_page.canvas.findings}=={'f1','f3'}
    text_finding=next(f for f in window.original_text.findings if f['id']=='f1')
    assert (text_finding['start'],text_finding['end'])==(4,6)
    window.original_page.go(1)
    assert window.original_page.canvas.findings[0]['id']=='f2'
    assert window.original_page.canvas.findings[0]['enabled'] is False


def test_hover_links_without_moving_page_view_or_fixed_selection(linked_window):
    window=linked_window;window.select_review_finding('f1')
    QApplication.processEvents()
    bar=window.original_page.canvas.verticalScrollBar();bar.setValue(100)
    before=(window.tabs.currentIndex(),window.original_page.index,bar.value())
    window.original_page.canvas.finding_hovered.emit('f3')
    assert window.findings.currentRow()==2
    assert window.selected_finding_id=='f1'
    assert window.original_text.selected_entity_id=='e2'
    assert (window.tabs.currentIndex(),window.original_page.index,bar.value())==before
    window.original_page.canvas.finding_hovered.emit('')
    assert window.findings.currentRow()==0
    assert window.original_text.selected_entity_id=='e1'


def test_occurrences_use_exact_entity_and_locate_across_files(linked_window):
    window=linked_window;window.select_review_finding('f1')
    assert window.occurrences.count()==3  # Same-name alias entity e2 is not included.
    assert not window.right_panel.isHidden()
    assert window.inspector_tabs.currentIndex()==1
    window.locate_occurrence(window.occurrences.item(2))
    assert window.current_id=='d2' and window.selected_finding_id=='f4'
    assert window.tabs.currentIndex()==0 and window.original_page.index==0
    assert window.files.currentItem().data(Qt.ItemDataRole.UserRole)=='d2'


def test_same_page_occurrences_have_distinct_context_and_active_marker(linked_window):
    window=linked_window;doc=window.selected_doc()
    doc['segments'][1]['location']['page']=0
    doc['segments'][1]['text']='张三另行支付。\n核对金额。'
    doc['revision']=2;window.render_snapshot();window.select_review_finding('f1')
    first=window.occurrences.item(0).text();second=window.occurrences.item(1).text()
    assert first.split('\n')[0]==second.split('\n')[0]
    assert '请求履行合同' in first and '另行支付' in second
    assert '已取消' in second and second.count('\n')==1
    assert [i['id'] for i in window.original_page.canvas.findings if i['selected']]==['f1']
    window.hover_review_finding('f2')
    assert [i['id'] for i in window.original_page.canvas.findings if i['selected']]==['f2']
    assert [i['id'] for i in window.original_text.findings if i['selected']]==['f2']
    window.hover_review_finding('')
    assert [i['id'] for i in window.original_page.canvas.findings if i['selected']]==['f1']


def test_material_derived_detail_is_literal_and_table_click_keeps_list(linked_window):
    window=linked_window;doc=window.selected_doc()
    doc['findings'][0]['original']='<img src="local.png">'
    window.select_review_finding('f1')
    assert window.entity_detail.textFormat()==Qt.TextFormat.PlainText
    assert '<img ' not in window.entity_detail.toolTip()
    assert '&lt;img' in window.entity_detail.toolTip()
    window.inspector_tabs.setCurrentIndex(0)
    window.findings.selectRow(2)
    assert window.selected_finding_id=='f3' and window.inspector_tabs.currentIndex()==0


@pytest.mark.parametrize(('action','expected'),[
    ('exclude_here',{'finding_id':'f1','enabled':False}),
    ('include_document_entity',{'entity_toggle':{'entity_id':'e1','scope':'document','enabled':True}}),
    ('exclude_project_entity',{'entity_toggle':{'entity_id':'e1','scope':'project','enabled':False}}),
])
def test_direct_actions_preserve_identity_and_explicit_scope(linked_window,action,expected):
    window=linked_window;window.review_finding_action('f1',action)
    assert window.bridge.sent[-1][:2]==('update_review',['d1',expected])
    assert window.state['entities'][0]['id']=='e1'


def test_old_docx_prepares_once_and_keeps_current_view(linked_window):
    window=linked_window;doc=window.selected_doc();doc['kind']='docx';doc['metadata']={}
    window.navigate('materials');window.navigate('review');window.tabs.setCurrentIndex(1)
    window.navigate('review');window.ensure_review_locations()
    assert [call[0] for call in window.bridge.sent].count('prepare_review')==1
    doc['metadata']['preview_location_version']=1
    window.active=None;window.handle_success({'method':'prepare_review'},{})
    assert window.tabs.currentIndex()==1 and window.current_page=='review'


def test_unmapped_occurrence_falls_back_to_text_and_sheet_stays_sheet(linked_window):
    window=linked_window;doc=window.selected_doc()
    doc['segments'][0]['location']={};doc['revision']=2;window.render_snapshot()
    window.select_review_finding('f1',locate=True)
    assert window.tabs.currentIndex()==1 and '纯文字' in window.status_label.text()
    doc['kind']='xlsx';doc['pages']=[]
    doc['segments'][0]['location']={'sheet':'台账','cell':'C3'}
    doc['revision']=3;window.render_snapshot()
    window.select_review_finding('f1',locate=True)
    assert window.tabs.currentIndex()==2
    index=window.source_sheet_table.currentIndex()
    assert (index.row(),index.column())==(2,2)
    assert window.source_sheet_model.data(index,Qt.ItemDataRole.BackgroundRole) is not None
    window.sheet_clicked(index,window.source_sheet_model)
    assert window.selected_finding_id=='f1' and window.tabs.currentIndex()==2
