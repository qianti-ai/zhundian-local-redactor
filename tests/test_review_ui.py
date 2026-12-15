import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import pytest
from PySide6.QtCore import QEvent,Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication
from PIL import Image
from local_redactor.risks import from_visual
from local_redactor.ui import MainWindow
from test_ui import FakeBridge,sample_state


@pytest.fixture
def workbench():
    app=QApplication.instance() or QApplication([])
    window=MainWindow(FakeBridge());window.timer.stop();window.worker_ready=True
    yield window
    # Deliver deferred page fitting while the offscreen widgets still exist.
    app.processEvents()
    window.active=None
    window.pending.clear()
    window.close()
    window.deleteLater()
    app.sendPostedEvents(window,QEvent.Type.DeferredDelete)


def state_with_segments():
    state=sample_state();doc=state['documents'][0]
    doc['findings']=[]
    doc['segments']=[{'id':'a','text':'😀甲方张三','location':{}},
                     {'id':'b','text':'乙方\r\n李四，张三','location':{}}]
    return state


def select_chars(window,start,end):
    content=window.original_text.toPlainText();cursor=window.original_text.textCursor()
    cursor.setPosition(len(content[:start].encode('utf-16-le'))//2)
    cursor.setPosition(len(content[:end].encode('utf-16-le'))//2,QTextCursor.MoveMode.KeepAnchor)
    window.original_text.setTextCursor(cursor)


def test_continuous_text_cross_segment_offsets_and_no_sentence_switch(workbench):
    workbench.state=state_with_segments();workbench.render_snapshot()
    assert workbench.original_text.toPlainText()=='😀甲方张三\n\n乙方\n李四，张三'
    select_chars(workbench,3,12)
    workbench.add_finding()
    method,args,_=workbench.bridge.sent[-1]
    assert method=='update_review'
    assert args[1]['add_many']==[{'segment_id':'a','start':3,'end':5,'kind':'person'},
                                {'segment_id':'b','start':0,'end':6,'kind':'person'}]
    # Moving the paragraph index only scrolls the same full text, never replaces it.
    workbench.rendering=False;workbench.segments.setCurrentIndex(1)
    assert '😀甲方张三\n\n乙方' in workbench.original_text.toPlainText()


def test_search_wrap_and_bulk_marks_keep_original_offsets(workbench):
    workbench.state=state_with_segments();workbench.render_snapshot()
    workbench.search_input.setText('张三');workbench.find_text()
    assert workbench.original_text.textCursor().selectedText()=='张三'
    workbench.find_text();workbench.find_text()
    assert workbench.original_text.textCursor().selectedText()=='张三'
    workbench.mark_all_occurrences()
    assert workbench.bridge.sent[-1][1][1]['add_many']==[
        {'segment_id':'a','start':3,'end':5,'kind':'person'},
        {'segment_id':'b','start':7,'end':9,'kind':'person'}]


def test_page_focus_width_and_synchronized_navigation(workbench,tmp_path):
    page=tmp_path/'page.png';Image.new('RGB',(1200,1700),'white').save(page)
    state=sample_state();doc=state['documents'][0];doc['kind']='pdf'
    doc['pages']=[{'path':str(page)},{'path':str(page)}]
    doc['candidate']={'pages':doc['pages'],'text':'safe','valid':True}
    workbench.state=state;workbench.render_snapshot();workbench.navigate('review');workbench.show()
    QApplication.processEvents()
    # Materials have their own route; opening review dedicates the window to pages.
    assert workbench.current_page=='review'
    assert not workbench.left_panel.isVisible() and not workbench.right_panel.isVisible()
    assert workbench.original_page.canvas.fit_mode=='width'
    assert workbench.center_panel.width()>workbench.width()*.9
    canvas=workbench.original_page.canvas
    assert abs(canvas.verticalScrollBar().value()-canvas.verticalScrollBar().minimum())<=1
    canvas.highlight([[30,1500,150,1650]],reveal=True)
    position=canvas.verticalScrollBar().value()
    assert position>canvas.verticalScrollBar().minimum()
    workbench.render_document()
    assert canvas.verticalScrollBar().value()==position
    workbench.original_page.go(1)
    assert workbench.result_page.index==1
    workbench.zoom_pages(workbench.original_page,workbench.result_page,1.25)
    assert workbench.result_page.canvas.fit_mode=='manual'
    workbench.toggle_findings()
    assert workbench.right_panel.isVisible()


def test_result_paging_redraws_original_ocr_and_visual_marks(workbench,tmp_path):
    state=sample_state()
    doc=state['documents'][0]
    doc['kind']='pdf'
    for i in range(2):
        page=tmp_path/f'page-{i}.png'
        Image.new('RGB',(300,450),'white').save(page)
        doc['pages'].append({'path':str(page)})
    doc['candidate']={'pages':doc['pages'],'text':'safe','valid':True}
    doc['segments'][0].update(text='姓名 张三',location={
        'page':1,'bbox':[20,20,120,40],'ocr':True,
        'char_boxes':[[20+i*20,20,40+i*20,40] for i in range(5)]})
    doc['visual_regions']=[
        {'id':'seal','kind':'seal','ink':'gray','page':1,'bbox':[40,70,160,190],'enabled':True},
        {'id':'kept','kind':'ocr_gap','page':1,'bbox':[40,200,100,220],'enabled':False,'reviewed':True}]
    workbench.state=state
    workbench.render_snapshot()
    canvas=workbench.original_page.canvas
    assert not canvas.mark_items and not canvas.finding_items
    workbench.sync_pages.setChecked(True)
    workbench.result_page.go(1)
    assert workbench.original_page.index==1
    assert [item.rect().getRect() for item in canvas.mark_items]==[(40,70,120,120)]
    assert [item.data(0) for item in canvas.finding_items]==['f1']
    workbench.result_page.go(0)
    assert not canvas.mark_items and not canvas.finding_items
    workbench.sync_pages.setChecked(False)
    workbench.result_page.go(1)
    assert workbench.original_page.index==0
    assert not canvas.mark_items and not canvas.finding_items


def test_grayscale_and_unread_regions_have_separate_review_actions(workbench):
    state=sample_state()
    doc=state['documents'][0]
    templates=[
        ('黑白章',dict(kind='seal',ink='gray')),
        ('黑白骑缝章',dict(kind='edge_seal',ink='gray')),
        ('黑白方章',dict(kind='seal',ink='gray',shape='square')),
        ('未读文字',dict(kind='ocr_gap')),
        ('印章',dict(kind='seal')),
        ('黑白章',dict(kind='seal',ink='gray'))]
    doc['visual_regions']=[dict(id=f'v{i}',page=i,bbox=[0,10,25,50],enabled=True,
                               reviewed=False,**values) for i,(_,values) in enumerate(templates)]
    doc['risks']=[from_visual(region) for region in doc['visual_regions']]
    workbench.state=state
    workbench.render_snapshot()
    panel=workbench.risks
    for i,(expected,_) in enumerate(templates):
        assert workbench.visual_regions.item(i).text()==f'第 {i+1} 页 · {expected} · 待复核'
        assert panel.items.item(i).text().endswith(expected)
        panel.items.setCurrentRow(i)
        assert panel.details.text().startswith(expected)
    assert '未读' in workbench.visual_regions.item(3).toolTip()
    panel.select_similar.click()
    assert panel.checked=={(doc['id'],doc['risks'][i]['id']) for i in (0,5)}


def test_visual_region_controls_send_stable_identity(workbench):
    state=sample_state();doc=state['documents'][0]
    doc['visual_regions']=[{'id':'seal1','kind':'edge_seal','page':2,'bbox':[0,10,25,50],'enabled':True,'reviewed':False}]
    workbench.state=state;workbench.render_snapshot()
    assert '骑缝章' in workbench.visual_regions.item(0).text()
    workbench.visual_regions.item(0).setCheckState(Qt.CheckState.Unchecked)
    assert workbench.bridge.sent[-1][1][1]=={'visual_region':{'id':'seal1','enabled':False,'reviewed':True}}
    workbench.detect_visuals()
    assert workbench.pending[-1]['method']=='detect_visuals'


def test_candidate_added_sheet_is_available_in_actual_preview(workbench):
    state=sample_state();doc=state['documents'][0];doc['kind']='xlsx';doc['findings']=[]
    doc['segments']=[{'id':'a','text':'源资料','location':{'sheet':'台账','cell':'A1'}}]
    doc['candidate']={'valid':True,'segments':[
        {'id':'a','text':'源资料','location':{'sheet':'台账','cell':'A1'}},
        {'id':'b','text':'〔机构_123456_001〕','location':{'sheet':'图片替换说明','cell':'A1'}}]}
    workbench.state=state;workbench.render_snapshot()
    assert [workbench.sheet_picker.itemText(i) for i in range(workbench.sheet_picker.count())]==['台账','图片替换说明']
    workbench.sheet_picker.setCurrentText('图片替换说明')
    assert not workbench.source_sheet_model.cells
    assert workbench.target_sheet_model.cells[(0,0)]=='〔机构_123456_001〕'


def test_candidate_export_warnings_are_visible_with_full_tooltip(workbench):
    state=sample_state();doc=state['documents'][0]
    doc['candidate']={'valid':True,'warnings':[
        '图片较窄，替换文字已移到附加说明区域。',
        {'code':'seal_overlap','message':'印章遮蔽区与正文重叠，请检查实际脱敏成果。'}]}
    workbench.state=state;workbench.render_snapshot()
    assert '图片较窄' in workbench.issue_label.text()
    assert '印章遮蔽区与正文重叠' in workbench.issue_label.text()
    assert workbench.issue_label.toolTip()==workbench.issue_label.text()
