"""Explicit release diagnostic: synthetic fixtures only, also runs inside frozen EXE."""
import json
import os
from pathlib import Path
import sys
import time


def gui_smoke(destination):
    """Exercise the real GUI entry and spawned worker without processing documents."""
    root=Path(destination).resolve()
    if root.exists() and any(root.iterdir()): return 2
    root.mkdir(parents=True,exist_ok=True)
    started=time.perf_counter()
    report={'frozen':bool(getattr(sys,'frozen',False)),'passed':False,
            'scope':'Real GUI entry, widgets, bundled font and worker startup; resource validation is separate.'}
    os.environ['QT_QPA_PLATFORM']='offscreen'
    bridge = None
    try:
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import QTimer
        from .ui import MainWindow,run as run_gui
        from .worker import ProcessBridge
        bridge = ProcessBridge(base_dir=root/'local')
        app=QApplication.instance() or QApplication([])
        def capture():
            windows=[window for window in app.topLevelWidgets() if isinstance(window,MainWindow)]
            elapsed = time.perf_counter() - started
            interactive = (len(windows) == 1 and windows[0].worker_ready
                           and windows[0].new_btn.isEnabled() and windows[0].open_btn.isEnabled())
            if not interactive and elapsed < 30 and bridge.alive():
                QTimer.singleShot(50, capture)
                return
            try:
                assert len(windows)==1,'main_window_missing'
                window=windows[0]
                assert window.bridge.alive(),'worker_not_running'
                assert interactive, 'project_controls_not_ready'
                report['interactive_seconds'] = round(elapsed, 3)
                report['resources_pending'] = bool(window.state.get('resources', {}).get('pending'))
                assert window.grab().save(str(root/'gui-startup.png')),'screenshot_save_failed'
                report['window_title']=window.windowTitle()
                report['font_family']=app.font().family()
                report['passed']=True
            except Exception as exc:
                report['error_type']=type(exc).__name__;report['error']=str(exc)
            finally:
                for window in windows:
                    window.timer.stop()
                    window.active=None;window.pending.clear()
                    window.close()
                app.quit()
        QTimer.singleShot(50,capture)
        run_gui(bridge=bridge)
    except Exception as exc:
        report['error_type']=type(exc).__name__;report['error']=str(exc)
    finally:
        if bridge is not None:
            bridge.stop(graceful=False)
        report['seconds']=round(time.perf_counter()-started,3)
        (root/'gui-smoke.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return 0 if report['passed'] else 1


def run(destination):
    root=Path(destination).resolve()
    if root.exists() and any(root.iterdir()): return 2
    root.mkdir(parents=True,exist_ok=True)
    report={'frozen':bool(getattr(sys,'frozen',False)),'synthetic_only':True,'checks':[],'phase_timings':[],'passed':False}
    started=time.perf_counter(); bridge=None
    try:
        from .worker import ProcessBridge
        from docx import Document
        from openpyxl import Workbook
        from PIL import Image,ImageDraw,ImageFont
        from .runtime import Runtime
        bridge=ProcessBridge(base_dir=root/'local')
        def request(method,*args):
            phase_started=time.monotonic()
            ident=bridge.send(method,list(args)); deadline=phase_started+240
            while time.monotonic()<deadline:
                for message in bridge.receive():
                    if message.get('event')=='fatal': raise RuntimeError('worker_start')
                    if message.get('id')==ident:
                        report['phase_timings'].append({'method':method,'seconds':round(time.monotonic()-phase_started,3),'ok':bool(message.get('ok'))})
                        if not message.get('ok'): raise RuntimeError(message.get('code','worker_error'))
                        return message['value']
                if not bridge.alive(): raise RuntimeError('worker_exited')
                time.sleep(.05)
            raise RuntimeError('worker_timeout')
        status=request('status')
        assert status['ready'] and not status.get('pending'), status
        assert all(status['components'][name]['ready'] for name in ('fonts','ocr','ner','libreoffice')), status
        report['checks'].append('bundled_resources_verified')
        request('create_project','打包程序虚构验收','synthetic-test-password')
        text=root/'咨询提问.txt';text.write_text('联系人：张三，手机13812345678。合同金额1000元。',encoding='utf-8')
        word=root/'虚构合同.docx'; doc=Document();doc.add_heading('虚构合同测试',0);doc.add_paragraph('联系人：张三，手机13812345678。合同金额1000元。');doc.save(word)
        book=root/'虚构台账.xlsx';wb=Workbook();ws=wb.active;ws.append(['联系人','手机','金额']);ws.append(['张三',13812345678,1000]);wb.save(book)
        scan=root/'虚构扫描.png';im=Image.new('RGB',(1300,300),'white');font=ImageFont.truetype(str(Runtime().font_path()),48);ImageDraw.Draw(im).text((40,80),'联系电话：13812345678',font=font,fill='black');im.save(scan)
        preview_id=None
        for source in (text,word,book,scan):
            state=request('import_file',str(source));ident=state['documents'][-1]['id']
            request('detect',ident);request('update_review',ident,{'confirm':True})
            state=request('generate',ident);candidate=state['documents'][-1]['candidate']
            assert candidate['valid'],candidate['issues']
            assert '13812345678' not in candidate['text']
            output=request('export',ident,str(root/'exports'/source.suffix[1:]))['exported_path']
            restored=request('restore',output)['restored']
            assert restored['valid'] and '13812345678' in restored['text'],source.suffix
            request('save_restored',str(root/'restored'/source.suffix[1:]))
            report['checks'].append(source.suffix[1:]+'_roundtrip')
            if source==word: preview_id=ident
        state=request('snapshot')
        request('backup',str(root/'synthetic.zdbackup'))
        reopened=request('open_project',str(root/'synthetic.zdbackup'),'synthetic-test-password')
        assert [d['id'] for d in reopened['documents']]==[d['id'] for d in state['documents']]
        assert [e['token'] for e in reopened['entities']]==[e['token'] for e in state['entities']]
        report['checks'].append('backup_reopen')
        recent=request('list_projects')
        assert not recent['unavailable'] and len(recent['items'])==2
        assert all(item['name']=='打包程序虚构验收' and item['count']==4 for item in recent['items'])
        assert len({item['code'] for item in recent['items']})==2
        assert {item['project_id'] for item in recent['items']}=={state['project']['id']}
        report['checks'].append('protected_project_history')
        # Actual process results supply the screenshot; there is no mocked application state.
        os.environ['QT_QPA_PLATFORM']='offscreen'
        from PySide6.QtWidgets import QApplication
        from .ui import MainWindow,STYLE,prepare_fonts
        app=QApplication.instance() or QApplication([]);app.setStyle('Fusion');prepare_fonts(app);app.setStyleSheet(STYLE)
        window=MainWindow(bridge);window.timer.stop();window.worker_ready=True
        window.status_label.setText('虚构材料自检完成：4 类文件均已导出并还原。')
        window.state=state;window.current_id=preview_id;window.render_snapshot();window.navigate('review');window.resize(1520,950);window.show();app.processEvents()
        assert window.grab().save(str(root/'packaged-preview.png'))
        window.close();bridge=None
        report['checks'].append('native_gui_render')
        report['passed']=True
    except Exception as exc:
        report['error_type']=type(exc).__name__
        # Diagnostics here use only the synthetic fixtures created above.
        report['error']=str(exc)
    finally:
        if bridge: bridge.stop(graceful=True)
        report['seconds']=round(time.perf_counter()-started,3)
        (root/'packaged-selftest.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return 0 if report['passed'] else 1
