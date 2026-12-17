"""Resume a saved review without trusting old output paths or rerunning detection."""
import copy
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication
from local_redactor.engine import Engine, DETECTION_VERSION
from local_redactor.errors import RedactorError
from local_redactor.worker import METHODS
from local_redactor.ui import MainWindow
from test_ui import FakeBridge, sample_state


def test_review_survives_relaunch_with_second_document_and_fresh_candidate(tmp_path):
    base = tmp_path/'local'
    password = 'example-password'
    e = Engine(base,tmp_path/'no-models')
    try:
        project = e.create_project('虚构复核进度',password,remember=False)['project']['path']
        e.import_text('第一份虚构材料')
        e.import_text('第二份虚构材料')
        doc = e._state()['documents'][1]
        doc.update(needs_detection=False, detection_version=DETECTION_VERSION, status='review')
        ident = doc['id']
        e.update_review(ident, {'add':{'segment_id':'text:0','start':3,'end':5,'kind':'person'}})
        saved = copy.deepcopy(doc['findings'])
        e.update_review(ident,{'confirm':True})
        assert doc['status']=='confirmed'
        e.generate(ident)
        old = doc['candidate']['path']
        assert doc['candidate']['valid']
        revision = doc['revision']
        assert 'save_position' in METHODS
        e.save_position(ident,0,1)
        with pytest.raises(RedactorError):
            e.save_position(ident,-1,1)
        assert doc['revision']==revision
    finally:
        e.close()
    e = Engine(base,tmp_path/'no-models')
    try:
        state = e.open_project(project,password,remember=False)
        assert state['project']['review_position']==dict(document_id=ident,page=0,tab=1)
        doc = state['documents'][1]
        assert doc['findings']==saved and doc['confirmed'] and doc['status']=='confirmed'
        assert doc['candidate'] is None
        with pytest.raises(RedactorError):
            e.export(ident,tmp_path/'out')
        rebuilt = e.generate(ident)['documents'][1]
        assert rebuilt['candidate']['valid'] and rebuilt['candidate']['path']!=old
        assert rebuilt['findings']==saved
    finally:
        e.close()


@pytest.mark.parametrize('confirmed', [False,True])
def test_resume_restores_original_page_and_view_and_never_calls_detect(tmp_path,confirmed):
    app = QApplication.instance() or QApplication([])
    w = MainWindow(FakeBridge())
    w.worker_ready = True
    w.timer.stop()
    state = sample_state()
    second = copy.deepcopy(state['documents'][0])
    page = tmp_path/'demo.png'
    Image.new('RGB',(300,400),'white').save(page)
    second.update(id='d2', kind='docx', confirmed=confirmed, needs_detection=False,
                  metadata={'preview_location_version':1}, pages=[{'path':str(page)}]*3)
    state['documents'].append(second)
    state['project']['review_position'] = dict(document_id='d2',page=2,tab=1)
    try:
        w.handle_success({'method':'open_project','context':{'password':'example'}},{'snapshot':state})
        app.processEvents()
        assert w.current_id=='d2' and w.current_page=='review'
        assert w.original_page.index==2 and w.tabs.currentIndex()==1
        assert [s[0] for s in w.bridge.sent] == ['prepare_review']
        w.ensure_review_locations()
        assert [s['method'] for s in w.pending] == (['generate'] if confirmed else [])
        assert not w.export_btn.isEnabled()
        assert not w.save_position()
        w.original_page.go(1)
        assert w.save_position()
        assert w.pending[-1]['args']==['d2',1,1]
    finally:
        w.credentials = w.active = None
        w.pending.clear()
        w.close()
        app.processEvents()
