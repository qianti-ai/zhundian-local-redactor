from test_ui import app, sample_state, window
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox


def test_audit_filter_and_submit(window, monkeypatch):
    state = sample_state()
    d = state['documents'][0]
    d.update(revision=3,review_checks=[
        dict(id='r1',source='literal',action='mark',kind='person',original='张三',
             context='原告【张三】',reason='短词核对',bulk=False,segment_id='s1',start=3,end=5),
        dict(id='r2',source='literal',action='mark',kind='custom',original='履行合同',
             context='【履行合同】',reason='同一原词',bulk=True,segment_id='s1',start=7,end=11)])
    window.state = state
    window.render_snapshot()
    window.navigate('review')
    window.audit_toggle.click()
    panel = window.audit
    assert window.inspector_tabs.currentWidget() == panel
    assert window.original_text.textCursor().selectedText() == '张三'
    assert not panel.similar.isEnabled()
    panel.all_long.click()
    assert [r['id'] for r in panel.targets()] == ['r2']
    panel.search.setText('张三')
    assert not panel.targets()
    panel.search.clear()
    panel.list.setCurrentRow(1)
    assert panel.similar.isEnabled()
    monkeypatch.setattr(QMessageBox,'question',lambda *_:QMessageBox.StandardButton.Yes)
    panel.apply_btn.click()
    assert window.bridge.sent[-1][1][1] == {'repair':{'revision':3,'ids':['r2']}}


def test_audit_open_on_export_block(window):
    state = sample_state()
    doc = state['documents'][0]
    doc.update(candidate=dict(valid=False,issues=[dict(code='residual',message='原词残留')]),
        review_checks=[dict(id='a',source='residual',reason='检查属性',action=None,original='导出检查')])
    window.state = state
    window.render_snapshot()
    window.navigate('review')
    window.handle_success({'method':'generate','args':['d1'],'context':{}},
                          {'result':state,'snapshot':state})
    assert window.inspector_tabs.currentWidget() == window.audit
    assert not window.export_btn.isEnabled() and not window.audit.apply_btn.isEnabled()



def test_simple_actions_follow_local_document_without_automatic_export(window,app):
    window.show()
    window.resize(1024,680)
    window.sync_enabled()
    assert not window.import_btn.isVisible() and not window.nav_review.isVisible()
    state = sample_state()
    doc = state['documents'][0]
    doc.update(needs_detection=True)
    window.state=state
    window.render_snapshot()
    assert window.import_btn.isVisible() and not window.detect_all_btn.isVisible()
    window.review_enter_btn.click()
    assert window.bridge.sent[-1][:2] == ('detect',['d1'])
    window.active = None
    doc.update(needs_detection=False)
    window.render_snapshot()
    app.processEvents()
    actions=(window.detect_btn,window.resolve_btn,window.confirm_btn,window.generate_btn,window.export_btn)
    assert [b for b in actions if b.isVisible()] == [window.confirm_btn]
    assert window.width()<=1024 and window.height()<=680
    assert not window.frame_btn.isVisible() and not window.mark_all_btn.isVisible()
    assert not any(a.menu() for a in window.tools_btn.menu().actions())
    window.original_text.selectAll()
    assert window.mark_all_btn.isVisible()
    window.confirm_btn.click()
    command=window.active
    assert command['method']=='update_review' and command['args']==['d1',{'confirm':True}]
    doc['confirmed']=True
    window.active=None
    window.handle_success(command,{'snapshot':state})
    assert window.active['method']=='generate'
    cmd=window.active
    window.active=None
    doc['candidate']=dict(valid=True,text='已脱敏',issues=[])
    window.handle_success(cmd,{'snapshot':state})
    assert [b for b in actions if b.isVisible()] == [window.export_btn]
    assert all(m!='export' for m,*_ in window.bridge.sent)


def test_side_actions_only_appear_for_an_actual_selection(window,app):
    window.state=sample_state()
    window.render_snapshot()
    window.navigate('review')
    window.show()
    window.set_focus(False)
    app.processEvents()
    assert not window.scope_btn.isVisible()
    assert not window.split_btn.isVisible()
    assert not window.inspector_tabs.isTabVisible(2)
    window.select_review_finding('f1')
    assert window.scope_btn.isVisible() and window.split_btn.isVisible()
    assert window.resegment_btn.isVisible() and not window.reselect_btn.isVisible()


def test_comparison_scroll_alignment_can_be_disabled(window,app,tmp_path):
    from PIL import Image
    state=sample_state()
    doc=state['documents'][0]
    for name,height in [('original',2200),('result',2500)]:
        Image.new('RGB',(960,height),'white').save(tmp_path/(name+'.png'))
    doc.update(kind='pdf',pages=[dict(path=str(tmp_path/'original.png'))],confirmed=True,
               candidate=dict(pages=[dict(path=str(tmp_path/'result.png'))],valid=True))
    window.state=state
    window.render_snapshot()
    window.navigate('review')
    window.resize(1280,720)
    window.show()
    app.processEvents()
    left,right=window.original_page.canvas,window.result_page.canvas
    a,b=left.verticalScrollBar(),right.verticalScrollBar()
    a.setValue(240)
    assert abs(a.value()/left.transform().m22()-b.value()/right.transform().m22())<3
    window.sync_pages.setChecked(False)
    old=b.value()
    a.setValue(0)
    assert old==b.value() and old>0
    window.sync_pages.setChecked(True)
    assert b.value()==0
