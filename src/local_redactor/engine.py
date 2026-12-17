"""Local application service. All public methods execute inside the UI worker."""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import uuid
from .storage import Vault, Workspace, app_home, local_restore_destination, unpack_backup
from .history import History
from .errors import RedactorError
from .mapping import LABELS, entity_for, restore_text
from .textops import apply_edits
from .detection import Detector
from .export_checks import verify_ai, verify_cells, detect_numbers

from . import risks, profiles
from .has import HasScanner

from .review_locations import LOCATION_VERSION

DETECTION_VERSION = 7
VISUAL_VERSION = 4


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024), b''): h.update(block)
    return h.hexdigest()


def issue(code,message): return {'code':code,'message':message,'blocking':True}


class Engine:
    def __init__(self,base_dir=None,resources=None):
        from .runtime import Runtime
        self.base=Path(base_dir or app_home()); self.base.mkdir(parents=True,exist_ok=True)
        self.workspace=Workspace(self.base)
        self.history=History(self.base)
        self._history_warning = ''
        self.runtime=Runtime(Path(resources) if resources else None)
        self.detector=Detector(self.runtime.root)
        self.has=HasScanner(self.runtime.root)
        self.vault=None; self.restored=None
        self._review_cache = {}

    def status(self):
        """Blocking check for explicit diagnostics and the worker's warm-up thread."""
        status=self.runtime.status()
        status['has']=self.has.status()
        return status

    def resource_snapshot(self):
        status=self.runtime.resource_snapshot()
        status['has']=self.has.status()
        return status

    def _state(self):
        if not self.vault: raise RedactorError('project','请先创建或打开事项。')
        return self.vault.data

    def list_projects(self):
        return self.history.list_projects()

    def _activate(self, vault, workspace, remember):
        self.has.close()
        if self.vault and self.vault is not vault:
            self.vault.close()
        if self.workspace is not workspace:
            self.workspace.close()
        self.vault, self.workspace = vault, workspace
        self.restored = None
        self._review_cache = {}
        self._history_warning = self.history.record(vault, remember)
        return self.snapshot()

    def create_project(self,name,password,profile='general',*,remember=True):
        profiles.profile(profile)
        if not name.strip(): raise RedactorError('name','请输入事项名称。')
        if len(password)<8: raise RedactorError('password','事项密码至少需要 8 个字符。')
        ident=uuid.uuid4().hex
        state={'id':ident,'name':name.strip(),'revision':1,'counter':0,'entities':[],'documents':[], 'policy':{'profile':profile,'dates':False,'amounts':False,'regions':False}}
        workspace = self.workspace if not self.vault and self.workspace.path.exists() else Workspace(self.base)
        try:
            vault = Vault(self.base/'projects'/ident,password,initial=state)
        except Exception:
            if workspace is not self.workspace:
                workspace.close()
            raise
        return self._activate(vault, workspace, remember)

    def open_project(self,path,password,*,remember=True):
        # Validate in isolation. A mistyped password or unreadable backup
        # must not discard the active project, preview or writer lock.
        path = Path(path)
        workspace = Workspace(self.base)
        vault = None
        try:
            backup = path.suffix.lower() in {'.zip','.zdbackup'}
            if backup:
                path = unpack_backup(path, workspace.path/'incoming')
            folder = path.parent if path.suffix == '.zdv' else path
            if self.vault and folder.absolute() == self.vault.path.absolute():
                vault = self.vault
                data = vault.reread(password)
            else:
                vault = Vault(path,password)
                data = vault.data
            self._load_documents(vault, workspace, data)
            if backup:
                vault.install_copy(self.base/'projects'/uuid.uuid4().hex)
        except Exception:
            if vault is not None and vault is not self.vault:
                vault.close()
            workspace.close()
            raise
        vault.data = data
        return self._activate(vault, workspace, remember)

    def _load_documents(self, vault, workspace, data):
        for doc in data['documents']:
            self._materialize(doc, vault, workspace)
            # A fresh preview is always required after reopening; candidate files are not trusted across sessions.
            doc['candidate']=None
            if doc.get('confirmed') and not doc.get('needs_detection'):
                doc['status']='confirmed'
            elif doc.get('status') in {'ready','exported','blocked','confirmed'}:
                doc['status']='review'
            if doc.get('enhancement',{}).get('status')=='running':
                doc['enhancement'].update(status='incomplete',message='上次增强识别被中断，请重试或返回标准识别。')
            if doc.get('visual_version',0)<VISUAL_VERSION and (doc.get('pages') or doc.get('visual_regions')) and doc['kind']!='text':
                doc['needs_visual_refresh']=True
            if doc.get('detection_version',1)<DETECTION_VERSION or doc.get('needs_visual_refresh'):
                doc['needs_detection']=True; doc['confirmed']=False; doc['status']='review'
                doc['issues']=[i for i in doc.get('issues',[]) if i.get('code')!='recognition_updated']
                doc['issues'].append({'code':'recognition_updated','message':'识别规则已更新。请重新识别，核对人名、机构、银行账号、产品名和药名，并检查扫描件和印章。历史还原字典仍保留。','blocking':False})

    def save_position(self, document_id, page, tab):
        # Only store navigation inside the encrypted project. This is not a review edit.
        doc = self._document(document_id)
        if (type(page) is not int or not 0 <= page < max(1,len(doc.get('pages',[])))
                or type(tab) is not int or tab not in (0,1,2)):
            raise RedactorError('position', '无法保存当前复核位置，请重新打开材料。')
        state = self._state()
        previous = state.get('review_position')
        state['review_position'] = {'document_id':document_id, 'page':page, 'tab':tab}
        try:
            self._save()
        except Exception:
            if previous is None:
                state.pop('review_position', None)
            else:
                state['review_position'] = previous
            raise

    def _save(self): self.vault.save()

    def _document(self,ident):
        for doc in self._state()['documents']:
            if doc['id']==ident: return doc
        raise RedactorError('document','找不到所选文件。')

    def _invalidate(self,doc):
        if doc.get('risks'):risks.sync(doc)
        doc['candidate']=None; doc['confirmed']=False
        if doc.get('status') not in {'imported','failed'}: doc['status']='review'
        doc['revision']=doc.get('revision',0)+1
        self._state()['revision']+=1

    def _persist_assets(self,doc):
        src=Path(doc['source_path'])
        # New IDs keep the last committed project readable if this worker is cancelled.
        blob=uuid.uuid4().hex
        self.vault.put_blob(blob,src.read_bytes()); doc['source_blob']=blob; doc['source_suffix']=src.suffix
        for page in doc.get('pages',[]):
            if not page.get('path') or not Path(page['path']).is_file(): continue
            page['blob']=uuid.uuid4().hex
            self.vault.put_blob(page['blob'],Path(page['path']).read_bytes())

    @staticmethod
    def _materialize(doc, vault, workspace):
        if (not re.fullmatch(r'[a-f0-9]{32}', doc['id'])
                or not re.fullmatch(r'\.[a-zA-Z0-9]+', doc['source_suffix'])):
            raise RedactorError('backup','材料记录无效，请检查事项或备份。')
        folder=workspace.path/doc['id']; folder.mkdir(exist_ok=True)
        src=folder/('source'+doc['source_suffix'])
        src.write_bytes(vault.get_blob(doc['source_blob'])); doc['source_path']=str(src)
        for index,page in enumerate(doc.get('pages',[])):
            if page.get('blob'):
                target=folder/f'page-{index}.png'; target.write_bytes(vault.get_blob(page['blob'])); page['path']=str(target)

    def _analyze(self,path,folder,password=None,*,returning=False,validation=False):
        from .office import analyze_office
        from .raster import analyze_raster
        folder.mkdir(parents=True,exist_ok=True)
        suffix=path.suffix.lower()
        if suffix in {'.doc','.wps','.xls'}:
            path=self.runtime.convert_office(path,folder/'converted','xlsx' if suffix=='.xls' else 'docx',password=password)
            suffix=path.suffix.lower()
        if suffix in {'.docx','.xlsx'}:
            doc=analyze_office(path,folder,self.runtime,password=password,restoring=returning,validation=validation)
            if doc['kind']=='docx':
                media_pages=[p for p in doc.get('pages',[]) if p.get('media')]
                pdf=self.runtime.convert_office(Path(doc['source_path']),folder/'preview','pdf')
                doc['pages']=self.runtime.render_pdf(pdf,folder/'pages',dpi=120)+media_pages
                if not returning and not validation:
                    self._attach_review_locations(doc,pdf)
            return doc
        if suffix in {'.pdf','.png','.jpg','.jpeg','.tif','.tiff','.bmp'}:
            return analyze_raster(path,folder,self.runtime,password=password,prefer_native=returning or validation,validation=validation)
        if suffix in {'.txt','.md'}:
            raw=path.read_bytes()
            try: text=raw.decode('utf-8-sig')
            except UnicodeDecodeError:
                try: text=raw.decode('gb18030')
                except UnicodeDecodeError: raise RedactorError('encoding','文本编码无法识别，请另存为 UTF-8。') from None
            # Offsets refer to the decoded input. Never translate LF a second time on Windows.
            normalized=folder/'source.txt'; normalized.write_text(text,encoding='utf-8',newline='')
            return {'kind':'text','source_path':str(normalized),'segments':[{'id':'text:0','text':text,'location':{}}], 'pages':[],'issues':[],'metadata':{}}
        raise RedactorError('format','该文件格式暂不支持。请导入 Word、Excel、PDF、图片或文本。')

    @staticmethod
    def _attach_review_locations(doc,pdf):
        # Display coordinates never feed export edits or residual validation.
        from .review_locations import attach_word_preview_locations
        try:
            metadata=attach_word_preview_locations(pdf,doc['pages'],doc['segments'])
        except Exception:
            for segment in doc['segments']:
                segment.get('location',{}).pop('preview_characters',None)
            metadata={'preview_location_version':LOCATION_VERSION,'preview_location_status':'unavailable',
                      'preview_location_issues':[{'reason':'页面文字定位不可用，请使用纯文字复核。'}]}
        doc.setdefault('metadata',{}).update(metadata)

    @staticmethod
    def _clear_review_locations(doc):
        # Never let an unverified page map authorize a text selection.
        for segment in doc['segments']:
            segment.get('location',{}).pop('preview_characters',None)
        doc.setdefault('metadata',{}).update({
            'preview_location_version':LOCATION_VERSION, 'preview_location_status':'unavailable',
            'preview_located_segments':0, 'preview_located_characters':0,
            'preview_location_issues':[{'reason':'原文档页面暂时无法定位，请使用纯文字复核。'}]})

    def prepare_review(self,document_id):
        """Add display-only anchors to existing Word matters without re-detection."""
        doc=self._document(document_id)
        if doc['kind']!='docx' or (doc.get('metadata',{}).get('preview_location_version')==LOCATION_VERSION
                and doc.get('metadata',{}).get('preview_location_status')!='unavailable'):
            return self.snapshot()
        folder=self.workspace.path/doc['id']/('view-'+uuid.uuid4().hex[:8])
        try:
            from .office import refresh_word_table_locations
            refresh_word_table_locations(Path(doc['source_path']),doc['segments'])
            pdf=self.runtime.convert_office(Path(doc['source_path']),folder/'pdf','pdf')
            pages=self.runtime.render_pdf(pdf,folder/'pages',dpi=120)
        except Exception:
            self._clear_review_locations(doc)
            self._save()
            return self.snapshot()
        # Do not replace the old preview until the entire new one can be persisted.
        updated = dict(doc, metadata=dict(doc.get('metadata',{})),
                       pages=pages+[p for p in doc.get('pages',[]) if p.get('media')],
                       segments=[dict(s,location=dict(s.get('location',{}))) for s in doc['segments']])
        self._attach_review_locations(updated,pdf)
        if updated['metadata'].get('preview_location_status')=='unavailable':
            self._clear_review_locations(doc)
            self._save()
            return self.snapshot()
        for page in pages:
            page['blob']=uuid.uuid4().hex
            self.vault.put_blob(page['blob'],Path(page['path']).read_bytes())
        doc['pages']=updated['pages']
        doc['metadata']=updated['metadata']
        for old,new in zip(doc['segments'],updated['segments']):
            old['location']=new['location']
        self._save()
        return self.snapshot()

    def import_file(self,path,password=None):
        self._state()
        source=Path(path)
        if not source.is_file(): raise RedactorError('file','所选文件不存在。')
        ident=uuid.uuid4().hex; folder=self.workspace.path/ident; folder.mkdir()
        original=folder/('input'+source.suffix.lower()); shutil.copyfile(source,original)
        doc=self._analyze(original,folder,password)
        doc.update({'visual_version':VISUAL_VERSION,'id':ident,'name':source.name,'status':'imported','findings':[],'candidate':None,'confirmed':False,'revision':1,'regions':[], 'original_hash':digest(original),'needs_detection':True})
        doc.setdefault('issues',[]); doc.setdefault('pages',[])
        # A file name is sensitive input too; it is never reused as the exported filename.
        doc['segments'].append({'id':'filename','text':source.name,'location':{'filename':True}})
        self._persist_assets(doc)
        raw_blob=uuid.uuid4().hex; self.vault.put_blob(raw_blob,original.read_bytes()); doc['original_blob']=raw_blob
        self._state()['documents'].append(doc); self._save()
        self._history_warning = self.history.record(self.vault, None)
        return self.snapshot()

    def import_text(self,text):
        self._state()
        if not str(text).strip(): raise RedactorError('empty','请先粘贴需要脱敏的提问。')
        folder=self.workspace.path/('paste-'+uuid.uuid4().hex); folder.mkdir()
        path=folder/'提问文本.txt'; path.write_text(str(text),encoding='utf-8',newline='')
        return self.import_file(path)

    def recalculate(self,document_id):
        doc=self._document(document_id)
        if doc['kind']!='xlsx': raise RedactorError('spreadsheet','仅 Excel 文件支持本地重算。')
        folder=self.workspace.path/doc['id']/('recalculate-'+uuid.uuid4().hex)
        recalculated=self.runtime.convert_office(Path(doc['source_path']),folder,'xlsx')
        fresh=self._analyze(recalculated,folder/'analysis')
        if any(i.get('code')=='formula_cache_missing' and i.get('blocking') for i in fresh.get('issues',[])):
            raise RedactorError('recalculation','本地重算后仍有无法取得的结果，请在原工作簿中修复公式。')
        before={s['id']:s['text'] for s in doc['segments']}
        changes=sum(before.get(s['id'])!=s['text'] for s in fresh['segments'])
        for key in ['source_path','segments','pages','issues','metadata','visual_regions']: doc[key]=fresh.get(key,{} if key=='metadata' else [])
        doc['segments'].append({'id':'filename','text':doc['name'],'location':{'filename':True}})
        doc['issues'].append({'code':'recalculated','message':f'已在本机重新计算，{changes} 个内容项发生变化；请重新识别并核对结果。','blocking':False})
        doc['findings']=[]; doc['needs_detection']=True;doc['risks']=[]; doc.pop('enhancement',None)
        self._invalidate(doc); doc['status']='imported'
        self._persist_assets(doc); self._save(); return self.snapshot()

    def detect(self,document_id):
        from .terms import apply_terms
        doc=self._document(document_id); state=self._state()
        if doc.get('needs_visual_refresh'):
            self.detect_visuals(document_id)
        self.runtime._verify('ner')
        doc.pop('enhancement',None)
        self._invalidate(doc)
        findings=[]
        predictions=self.detector.find_many(doc['segments'],state['policy'])
        profiles.apply_profile(doc,state['policy'],predictions)
        if doc['kind']=='xlsx':
            from .ledger import add_accounts
            add_accounts(doc,predictions)
        apply_terms(doc,state,predictions)
        # Mapping history keeps numbering stable even for unconfirmed entities.
        # Only positive review decisions can propagate a literal to new contexts.
        lookup={(e['original'],e['kind']):e for e in state['entities']
                if not e.get('split') and not e.get('inactive')}
        for segment in doc['segments']:
            text=segment['text']
            items=predictions[segment['id']]
            for item in items:
                entity=entity_for(state,item['original'],item['kind'],lookup=lookup)
                if item['kind']=='amount' and item['start']==0 and item['end']==len(text) and segment.get('location',{}).get('scalar_type'):
                    entity['scalar_type']=segment['location']['scalar_type']
                findings.append({**item,'id':uuid.uuid4().hex,'segment_id':segment['id'],'entity_id':entity['id'],'enabled':True})
        # Keep explicit additions/exclusions when the source locations are unchanged.
        existing={(f['segment_id'],f['start'],f['end'],f['original']):f for f in doc.get('findings',[])}
        entity_by_id={e['id']:e for e in state['entities']}
        for f in findings:
            previous=existing.get((f['segment_id'],f['start'],f['end'],f['original']))
            if previous:
                f['enabled']=previous.get('enabled',True)
                f['reviewed']=previous.get('reviewed',False)
                if previous.get('manual') or entity_by_id.get(previous['entity_id'],{}).get('split'):
                    f['entity_id']=previous['entity_id'];f['manual']=previous.get('manual',False)
        segment_by_id={s['id']:s for s in doc['segments']}
        preserved=[]
        for old in doc.get('findings',[]):
            if not (old.get('manual') or old.get('superseded')): continue
            segment=segment_by_id.get(old['segment_id'])
            if segment and segment['text'][old['start']:old['end']]==old['original']:
                preserved.append(old)
        # Manual decisions win over automatic/learned spans, including an old
        # merged name. Preserve historical superseded records separately so
        # processing several manual parts cannot delete each other's history.
        grouped={}
        for old in preserved:grouped.setdefault(old['segment_id'],[]).append(old)
        findings=[f for f in findings if not any(
            self._finding_overlap(f,old) and (old.get('manual') and not old.get('superseded')
                or (f['start'],f['end'])==(old['start'],old['end'])) for old in grouped.get(f['segment_id'],[]))]
        findings.extend(preserved)
        doc['findings']=findings; doc['status']='review'; doc['needs_detection']=False;doc['detection_version']=DETECTION_VERSION
        doc['issues']=[i for i in doc.get('issues',[]) if i.get('code')!='recognition_updated']
        risks.rebuild(doc)
        self._save(); return self.snapshot()

    def enhance(self,document_id,*,progress=None):
        doc=self._document(document_id)
        if doc.get('needs_detection'):
            raise RedactorError('detect_first','请先完成标准识别。')
        self._invalidate(doc)
        doc['risks']=[r for r in doc.get('risks',[]) if r['source']!='has']
        status=doc['enhancement']={'status':'running','processed':0,'total':0,'message':'本机正在补查。'}
        self._save()  # Cancellation kills the worker. Reopening must not report success.
        revision=doc['revision']
        def advance(done,total):
            status.update(processed=done,total=total)
            if progress:progress(done,total)
        try:
            policy=self._state().get('policy',{})
            options={'policy':policy} if policy.get('regions') else {}
            result=self.has.scan(doc['segments'],doc['findings'],progress=advance,**options)
            if not result.get('complete') or doc['revision']!=revision:
                raise RedactorError('has_incomplete','内容或识别结果不完整，请重试。')
            from .has_boundaries import review_suggestions
            pending=review_suggestions(doc,self._state()['entities'],result['candidates'])
            boundaries=sum('boundary_change' in r for r in pending)
            doc['risks'].extend(pending)
            status.update(status='complete',processed=result['chunks'],total=result['chunks'],
                          boundaries=boundaries,
                          message=f"新增 {len(pending)} 个建议，含 {boundaries} 处机构边界。{result['unmatched']} 个无法定位的模型输出已丢弃，{result['skipped_numeric']} 段纯数字沿用规则。")
            self._save()
            return self.snapshot()
        except Exception as exc:
            status.update(status='incomplete',message='增强识别未完成，请重试或返回标准识别。')
            doc['risks']=[r for r in doc['risks'] if r['source']!='has']
            self._save()
            if isinstance(exc,RedactorError):raise
            raise RedactorError('has_failed',status['message']) from None

    def detect_visuals(self,document_id):
        """Reanalyse a local copy to add seal review and improved OCR to existing matters."""
        doc=self._document(document_id)
        if doc['kind'] not in {'docx','xlsx','pdf','image'}:
            raise RedactorError('visual_format','当前文本文件没有可检查的图片页面。')
        folder=self.workspace.path/doc['id']/('scan-'+uuid.uuid4().hex[:8])
        fresh=self._analyze(Path(doc['source_path']),folder)
        old_segments={s['id']:s for s in doc['segments']}
        old_findings=list(doc['findings'])
        old_visuals=list(doc.get('visual_regions',[]))
        def same_site(before,after):
            a=before.get('location',{});b=after.get('location',{})
            return all(a.get(k)==b.get(k) for k in ('page','media','bbox','part','paragraph','cell','sheet_index'))
        for segment in fresh['segments']:
            previous=old_segments.get(segment['id'])
            if previous and same_site(previous,segment) and previous.get('raw_text')==segment['text']:
                segment.update(text=previous['text'],raw_text=previous['raw_text'])
        for key in ('source_path','segments','pages','issues','metadata','visual_regions'):
            doc[key]=fresh.get(key,{} if key=='metadata' else [])
        doc['segments'].append({'id':'filename','text':doc['name'],'location':{'filename':True}})
        current={s['id']:s for s in doc['segments']}
        doc['findings']=[f for f in doc['findings'] if f['segment_id'] in current and f['segment_id'] in old_segments and same_site(old_segments[f['segment_id']],current[f['segment_id']]) and current[f['segment_id']]['text'][f['start']:f['end']]==f['original']]
        doc.update(needs_detection=True,visual_version=VISUAL_VERSION,needs_visual_refresh=False)
        doc.pop('enhancement',None)
        doc['risks']=[]
        def location(x):
            return (x.get('page'),x.get('media'),x.get('kind'),tuple(x.get('bbox',())))
        candidates={location(v):v for v in doc.get('visual_regions',[])}
        carried={f['id'] for f in doc['findings']}
        changed=sum(1 for f in old_findings if f['id'] not in carried and
                    (f.get('manual') or f.get('reviewed') or not f.get('enabled',True)))
        for old in old_visuals:
            if not old.get('reviewed'):continue
            new=candidates.get(location(old))
            if new:new.update(reviewed=True,enabled=old.get('enabled',True))
            else:changed+=1
        if changed:
            doc.setdefault('migration_risks',[]).append(risks.risk('migration',
                f'重新识别后有 {changed} 条旧复核决定无法对应原位置，请对照原件重新标记，核对完再点明确保留。',level='high',original='旧版位置变化',action_label='请先补标'))
        doc['issues'].append({'code':'visual_rescanned','message':'已重新检查印章并更新扫描文字，请重新识别、核对文字及印章候选后确认。','blocking':False})
        self._invalidate(doc);self._persist_assets(doc);self._save()
        return self.snapshot()

    @staticmethod
    def _finding_overlap(first,second):
        return (first.get('segment_id') is not None and first.get('segment_id')==second.get('segment_id')
                and all(isinstance(f.get(k),int) and not isinstance(f.get(k),bool)
                        for f in (first,second) for k in ('start','end'))
                and first['start']<second['end'] and first['end']>second['start'])

    @staticmethod
    def _check_finding_overlaps(findings):
        grouped={}
        for finding in findings:
            if finding.get('segment_id') is None or not all(isinstance(finding.get(k),int) and not isinstance(finding.get(k),bool) for k in ('start','end')):
                continue
            grouped.setdefault(finding['segment_id'],[]).append(finding)
        for values in grouped.values():
            previous_end=-1
            for finding in sorted(values,key=lambda f:(f['start'],f['end'])):
                if finding['start']<previous_end:
                    raise RedactorError('overlap','选区与仍在脱敏的标记重叠，请先取消冲突标记，不能同时恢复旧项与拆分后的新项。')
                previous_end=finding['end']

    def _validated_additions(self,doc,items,*,ignore_ids=()):
        if not isinstance(items,list) or not items:
            raise RedactorError('selection','请至少选择一个有效的原文字段。')
        segments={s['id']:s for s in doc['segments']}
        selections=[]
        for item in items:
            if (not isinstance(item,dict) or set(item)-{'segment_id','start','end','kind'}
                    or not isinstance(item.get('segment_id'),str)):
                raise RedactorError('selection','请选择有效的原文字段。')
            seg=segments.get(item.get('segment_id'))
            if (not seg or not all(isinstance(item.get(k),int) and not isinstance(item.get(k),bool) for k in ('start','end'))
                    or not 0<=item['start']<item['end']<=len(seg['text'])
                    or not seg['text'][item['start']:item['end']].strip()):
                raise RedactorError('selection','请选择有效的原文字段。')
            kind=item.get('kind','custom')
            if not isinstance(kind,str) or kind not in LABELS:
                raise RedactorError('selection','请选择有效的脱敏类型。')
            selections.append({**item,'kind':kind,'original':seg['text'][item['start']:item['end']],'enabled':True})
        self._check_finding_overlaps([f for f in doc['findings'] if f.get('enabled',True) and f['id'] not in ignore_ids]+selections)
        return selections

    def _commit_additions(self,doc,selections):
        state=self._state();segments={s['id']:s for s in doc['segments']}
        created=[]
        lookup={(e['original'],e['kind']):e for e in state['entities'] if not e.get('split')}
        for item in selections:
            seg=segments[item['segment_id']]
            entity=entity_for(state,item['original'],item['kind'],lookup=lookup)
            if entity['kind']=='amount' and item['start']==0 and item['end']==len(seg['text']) and seg.get('location',{}).get('scalar_type'):
                entity['scalar_type']=seg['location']['scalar_type']
            finding={**item,'id':uuid.uuid4().hex,'kind':entity['kind'],'entity_id':entity['id'],'confidence':1.0,'manual':True}
            doc['findings'].append(finding);created.append(finding)
        return created

    def _add_findings(self,doc,items):
        selections=self._validated_additions(doc,items)
        previous=list(doc['findings'])
        created=self._commit_additions(doc,selections)
        # The older cancel-then-manually-mark workflow is also a replacement,
        # rather than a public-text exemption for the newly selected source span.
        for old in previous:
            replacements=[f['id'] for f in created if not old.get('enabled',True) and self._finding_overlap(old,f)]
            if replacements:
                old['superseded']=True
                old['superseded_by']=list(dict.fromkeys(old.get('superseded_by',[])+replacements))
        return created

    def _replace_finding(self,doc,updates):
        if set(updates)!={'replace_finding'}:
            raise RedactorError('selection','请分开提交复核操作。')
        change=updates['replace_finding']
        if not isinstance(change,dict) or set(change)!={'finding_id','parts'}:
            raise RedactorError('selection','请指定要重新划分的标记和新范围。')
        old=next((f for f in doc['findings'] if f['id']==change['finding_id']),None)
        if old is None:
            raise RedactorError('finding','该标记已失效，请刷新后重新选择。')
        source=next((s for s in doc['segments'] if s['id']==old['segment_id']),None)
        if (source is None or not 0<=old['start']<old['end']<=len(source['text'])
                or source['text'][old['start']:old['end']]!=old['original']):
            raise RedactorError('selection','原标记对应的文字已改变，请重新识别。')
        parts=change['parts'];items=[]
        if not isinstance(parts,list) or not parts:
            raise RedactorError('selection','请至少保留一个新的脱敏范围。')
        for part in parts:
            if (not isinstance(part,dict) or set(part)-{'start','end','kind'}
                    or not all(isinstance(part.get(k),int) and not isinstance(part.get(k),bool) for k in ('start','end'))
                    or not 0<=part['start']<part['end']<=old['end']-old['start']):
                raise RedactorError('selection','新范围必须非空且位于原标记内。')
            items.append({'segment_id':old['segment_id'],'start':old['start']+part['start'],
                          'end':old['start']+part['end'],'kind':part.get('kind',old['kind'])})
        selections=self._validated_additions(doc,items,ignore_ids={old['id']})
        # All bounds, types and overlaps are checked before touching the dictionary,
        # original decision, candidate, or document/project version.
        created=self._commit_additions(doc,selections)
        old['enabled']=False;old['superseded']=True;old['superseded_by']=[f['id'] for f in created]
        for finding in created:finding['replaces_finding_id']=old['id']
        self._invalidate(doc);self._save()
        return self.snapshot()

    def update_review(self,document_id,updates):
        doc=self._document(document_id); state=self._state()
        if 'repair' in updates:
            if set(updates) != {'repair'} or doc.get('needs_detection'):
                raise RedactorError('stale','请重新识别后再处理复查提示。')
            from .review_audit import repair
            return repair(self, doc, updates['repair'])
        if 'risk_decision' in updates:
            if doc.get('needs_detection'):raise RedactorError('detect_first','请先完成自动识别。')
            risks.decide(self,doc,updates['risk_decision'])
            self._invalidate(doc);self._save()
            return self.snapshot()
        if updates.get('discard_enhancement'):
            self._invalidate(doc)
            doc.pop('enhancement',None)
            doc['risks']=[r for r in doc.get('risks',[]) if r['source']!='has']
            self._save()
            return self.snapshot()
        if 'account_column' in updates:
            from .ledger import column_targets
            col=updates['account_column']
            targets=column_targets(doc,col)
            wanted={(s['segment_id'],s['start'],s['end']):s for s in targets}
            existing={}
            for f in doc['findings']:
                key=(f['segment_id'],f['start'],f['end'])
                if key in wanted and not f.get('superseded'):
                    if key not in existing or f['enabled']:existing[key]=f
            if not col['enabled']:
                matched=[f['id'] for f in existing.values() if f['kind']=='bank_account']
                if not matched:raise RedactorError('column','该列没有可取消的账号标记。')
                return self._toggle_review_findings(doc,{'finding_ids':matched,'enabled':False})
            new=[v for k,v in wanted.items() if k not in existing or existing[k]['kind']!='bank_account']
            ids={f['id'] for f in existing.values()}
            self._check_finding_overlaps([f for f in doc['findings'] if f['enabled'] and f['id'] not in ids]+targets)
            selections=self._validated_additions(doc,new,ignore_ids=ids) if new else []
            for f in existing.values():
                bank=f['kind']=='bank_account'
                f.update(enabled=bank,reviewed=True,manual=True,superseded=not bank)
            for f in self._commit_additions(doc,selections):f['reviewed']=True
            self._invalidate(doc);self._save()
            return self.snapshot()
        if 'replace_finding' in updates:
            return self._replace_finding(doc,updates)
        if 'finding_id' in updates or 'finding_ids' in updates or 'entity_toggle' in updates:
            return self._toggle_review_findings(doc,updates)
        if 'add' in updates or 'add_many' in updates:
            if set(updates) not in ({'add'},{'add_many'}):
                raise RedactorError('selection','请分开提交复核操作。')
            self._add_findings(doc,[updates['add']] if 'add' in updates else updates['add_many'])
            self._invalidate(doc);self._save()
            return self.snapshot()
        if updates.get('confirm'):
            if doc.get('needs_detection'): raise RedactorError('detect_first','请先完成自动识别。')
            if any(i.get('blocking') for i in doc.get('issues',[])): raise RedactorError('blocked','文件有未解决的处理问题，不能确认完成。')
            risks.require_resolved(doc)
            doc['confirmed']=True
            if not doc.get('candidate'):
                doc['status']='confirmed'
            self._save()
            return self.snapshot()
        if 'policy' in updates and 'profile' in updates['policy']:profiles.profile(updates['policy']['profile'])
        self._invalidate(doc)
        if 'policy' in updates:
            if 'profile' in updates['policy']:
                state['policy']['profile']=profiles.profile(updates['policy']['profile'])
            state['policy'].update({k:bool(v) for k,v in updates['policy'].items() if k in {'dates','amounts','regions'}})
            for other in state['documents']:
                self._invalidate(other); other['needs_detection']=True;other['risks']=[];other.pop('enhancement',None)
        if 'visual_region' in updates:
            change=updates['visual_region'];region=next((r for r in doc.get('visual_regions',[]) if r['id']==change['id']),None)
            if region is None:raise RedactorError('region','该印章候选已失效，请重新检查。')
            region['enabled']=bool(change['enabled']);region['reviewed']=True
            risks.sync(doc)
        if 'split' in updates:
            f=next(f for f in doc['findings'] if f['id']==updates['split'])
            previous=next(e for e in state['entities'] if e['id']==f['entity_id'])
            entity=entity_for(state,f['original'],f['kind'],force=True); f['entity_id']=entity['id']
            if previous.get('scalar_type'): entity['scalar_type']=previous['scalar_type']
        if 'link' in updates:
            state.pop('last_alias_action',None)
            values={e['id']:e for e in state['entities']}; data=updates['link']
            if data['entity_id'] not in values or data['target_id'] not in values: raise RedactorError('entity','关联主体已失效。')
            a=values[data['entity_id']]; b=values[data['target_id']]
            groups={a.get('group_id') or a['id'],b.get('group_id') or b['id']}
            group=b.get('group_id') or b['id']
            for entity in state['entities']:
                if (entity.get('group_id') or entity['id']) in groups: entity['group_id']=group
            for other in state['documents']:
                if other is not doc: self._invalidate(other)
        if 'region' in updates:
            region=updates['region']; box=region.get('bbox',[])
            if len(box)!=4 or box[2]<=box[0] or box[3]<=box[1]: raise RedactorError('region','请选择有效遮蔽区域。')
            doc['regions'].append(region)
        if 'remove_region' in updates:
            index=int(updates['remove_region'])
            if not 0<=index<len(doc['regions']): raise RedactorError('region','所选遮蔽区域已失效。')
            removed=doc['regions'].pop(index)
            for item in doc.get('risks',[]):
                if item['id']==removed.get('risk_id'):item['decision']='pending'
        if 'edit_text' in updates:
            change=updates['edit_text']; seg=next(s for s in doc['segments'] if s['id']==change['segment_id'])
            loc=seg.get('location',{})
            if not ('bbox' in loc and ('page' in loc or 'media' in loc)): raise RedactorError('ocr_only','仅扫描识别文字支持纠错；正文请使用补标功能。')
            seg.setdefault('raw_text',seg['text']); seg['text']=str(change['text'])
            doc['findings']=[f for f in doc['findings'] if f['segment_id']!=seg['id']]; doc['needs_detection']=True
        self._save(); return self.snapshot()

    def _toggle_review_findings(self,doc,updates):
        """Validate the entire scope before changing any occurrence or candidate."""
        state=self._state()
        affected=[]
        if 'entity_toggle' in updates:
            if set(updates)!={'entity_toggle'}:
                raise RedactorError('selection','请分开提交复核操作。')
            change=updates['entity_toggle']
            if not isinstance(change,dict) or change.get('scope') not in {'document','project'}:
                raise RedactorError('scope','请选择本文件或本事项的同一脱敏项。')
            entity_id=change.get('entity_id')
            if not any(e['id']==entity_id for e in state['entities']):
                raise RedactorError('entity','所选脱敏项已失效。')
            enabled=change.get('enabled')
            documents=state['documents'] if change['scope']=='project' else [doc]
            for other in documents:
                findings=[f for f in other['findings'] if f['entity_id']==entity_id]
                if findings:affected.append((other,findings))
            if not affected:raise RedactorError('finding','所选范围内没有该脱敏项。')
        elif 'finding_id' in updates:
            if set(updates)-{'finding_id','enabled'}:
                raise RedactorError('selection','请分开提交复核操作。')
            finding=next((f for f in doc['findings'] if f['id']==updates['finding_id']),None)
            if finding is None:raise RedactorError('finding','该标记已失效。')
            affected=[(doc,[finding])];enabled=updates.get('enabled',True)
        else:
            if set(updates)-{'finding_ids','enabled'}:
                raise RedactorError('selection','请分开提交复核操作。')
            ids=updates['finding_ids'];enabled=updates.get('enabled')
            available={f['id']:f for f in doc['findings']}
            if not isinstance(ids,list) or not ids or any(not isinstance(i,str) or i not in available for i in ids):
                raise RedactorError('finding','部分标记已失效，请刷新后重新选择。')
            affected=[(doc,[available[i] for i in dict.fromkeys(ids)])]
        if not isinstance(enabled,bool):
            raise RedactorError('selection','请明确选择取消或恢复脱敏。')
        if enabled:
            for other,findings in affected:
                chosen={f['id'] for f in findings}
                self._check_finding_overlaps([f for f in other['findings'] if f.get('enabled',True) or f['id'] in chosen])
        for other,findings in affected:
            for finding in findings:
                finding['enabled']=enabled;finding['reviewed']=True
                if enabled and finding.get('superseded'):
                    finding['superseded']=False;finding['manual']=True
            self._invalidate(other)
        self._save()
        return self.snapshot()

    def _edits(self,doc):
        entities={e['id']:e for e in self._state()['entities']}
        edits=[]
        for f in doc['findings']:
            e=entities[f['entity_id']]
            if f['enabled'] and e.get('enabled',True) and f['segment_id']!='filename':
                edits.append({'segment_id':f['segment_id'],'start':f['start'],'end':f['end'],'replacement':e['token']})
        return edits

    def _public_aliases(self,doc):
        groups={}
        used={f['entity_id'] for f in doc['findings'] if f['enabled'] and f['segment_id']!='filename'}
        for entity in self._state()['entities']:
            if entity['id'] in used and entity.get('group_id'): groups.setdefault(entity['group_id'],[]).append(entity['token'])
        return [tokens for tokens in groups.values() if len(tokens)>1]

    def _write(self,doc,edits,output,folder,*,restoring=False):
        regions=list(doc.get('regions',[]))
        if not restoring:
            selected=[r for r in doc.get('visual_regions',[]) if r.get('enabled')]
            risks.require_resolved(doc)
            regions+=selected
        if doc['kind'] in {'docx','xlsx'}:
            from .office import export_office
            return export_office(doc,edits,regions,output,folder,self.runtime,restoring=restoring)
        if doc['kind'] in {'pdf','image'}:
            from .raster import export_raster
            return export_raster(doc,edits,regions,output,folder,self.runtime)
        content='\n'.join(apply_edits(s['text'],[e for e in edits if e['segment_id']==s['id']]) for s in doc['segments'] if s['id']!='filename')
        output.write_text(content,encoding='utf-8',newline=''); return {'path':str(output),'warnings':[]}

    def _validate(self,original,exported,analysis):
        from .office import office_text
        texts=office_text(exported,include_metadata=True) if original['kind'] in {'docx','xlsx'} else []
        channels=['\n'.join(texts),'\n'.join(s['text'] for s in analysis['segments'])]
        if analysis.get('validation_segments'):
            channels.append('\n'.join(s['text'] for s in analysis['validation_segments']))
        if analysis.get('validation_fragments'):
            channels.append('\n'.join(analysis['validation_fragments']))
        issues=[i for i in analysis.get('issues',[]) if i.get('blocking')]
        from .visual_redaction import visual_issues
        issues.extend(visual_issues(original,analysis))
        confirmed={f['original'] for f in original['findings'] if f['enabled'] and f['segment_id']!='filename'}
        from collections import Counter
        active={}
        for f in original['findings']:
            if f['enabled']:active.setdefault(f.get('segment_id'),[]).append(f)
        exempt=Counter(f['original'] for f in original['findings']
                       if not f['enabled'] and not f.get('superseded') and f['segment_id']!='filename'
                       and not any(self._finding_overlap(f,other) for other in active.get(f.get('segment_id'),())))
        from .export_checks import residual
        if residual(confirmed,channels,exempt):
            issues.append(issue('residual','导出复查发现已确认的原始敏感内容，已阻止外发。'))
        # Independent number rules, excluding exact values intentionally reviewed as public.
        number_channels=['\n'.join(office_text(exported,include_metadata=False))] if original['kind'] in {'docx','xlsx'} else []
        number_channels.extend(channels[1:])
        tokens={e['token'] for e in self._state()['entities']}
        issues.extend(detect_numbers(number_channels,tokens,exempt,per_line=original['kind']=='xlsx'))
        if original['kind']=='xlsx':
            issues.extend(verify_cells(original,analysis,self._edits(original)))
        return issues

    def generate(self,document_id):
        doc=self._document(document_id)
        if not doc.get('confirmed') or doc.get('needs_detection'): raise RedactorError('review','请完成识别并确认人工复核后再生成。')
        if any(i.get('blocking') for i in doc.get('issues',[])): raise RedactorError('blocked','存在未处理的内容，不能生成外发成果。')
        folder=self.workspace.path/doc['id']/('candidate-'+uuid.uuid4().hex); folder.mkdir()
        suffix={'docx':'.docx','xlsx':'.xlsx','pdf':'.pdf','image':'.pdf','text':'.txt'}[doc['kind']]
        target=folder/('脱敏_'+doc['id'][:8]+suffix)
        edits=self._edits(doc)
        result=self._write(doc,edits,target,folder)
        analysis=self._analyze(target,folder/'check',validation=True)
        errors=self._validate(doc,target,analysis)
        result.setdefault('warnings',[]).extend(i['message'] for i in analysis.get('issues',[]) if i.get('code')=='ocr_fragments')
        text='\n'.join(s['text'] for s in analysis['segments'])
        aliases=self._public_aliases(doc)
        if aliases:
            text+='\n\n主体别名关系（以下占位符属于同一主体，返回时保留各自写法）：\n'+'\n'.join(' = '.join(tokens) for tokens in aliases)
        textpath=target.with_suffix('.ai.txt'); textpath.write_text(text,encoding='utf-8',newline='')
        errors.extend(verify_ai(textpath,analysis,aliases,self._state()['entities']))
        doc['candidate']={'path':str(target),'text_path':str(textpath),'pages':analysis.get('pages',[]),'segments':analysis['segments'],'kind':analysis['kind'],'text':text,'valid':not errors,'issues':errors,'warnings':result.get('warnings',[]),'revision':doc['revision'],'dictionary_version':self._state()['revision'],'alias_groups':aliases,'sha256':digest(target),'text_sha256':digest(textpath)}
        if errors and analysis.get('validation_segments'):
            doc['candidate']['review_segments'] = [
                {'text':seg['text'],'location':{k:loc[k] for k in ('page','media','bbox') if k in loc}}
                for seg in analysis['validation_segments'] if 'bbox' in (loc:=seg.get('location',{}))]
        doc['status']='ready' if not errors else 'blocked'; self._save()
        return self.snapshot()

    def export(self,document_id,destination_dir):
        doc=self._document(document_id); candidate=doc.get('candidate')
        if not candidate or not candidate['valid'] or candidate['revision']!=doc['revision'] or not doc.get('confirmed'):
            raise RedactorError('candidate','请先生成并通过校验的最新脱敏成果。')
        if digest(candidate['path'])!=candidate['sha256'] or digest(candidate['text_path'])!=candidate['text_sha256']:
            raise RedactorError('changed','候选文件已改变，请重新生成。')
        risks.require_resolved(doc)
        destination=Path(destination_dir); destination.mkdir(parents=True,exist_ok=True)
        target=destination/Path(candidate['path']).name
        text_target=destination/Path(candidate['text_path']).name
        manifest=destination/(target.stem+'.manifest.json')
        if any(p.exists() for p in (target,text_target,manifest)):
            raise RedactorError('exists','该目录已有同名成果，请选择新的空目录。')
        shutil.copyfile(candidate['path'],target); shutil.copyfile(candidate['text_path'],text_target)
        manifest.write_text(json.dumps({'schema':1,'project_id':self._state()['id'],'document_id':doc['id'],'dictionary_version':candidate['dictionary_version'],'output_sha256':candidate['sha256'],'text_sha256':candidate['text_sha256'],'alias_groups':candidate['alias_groups']},indent=2),encoding='utf-8')
        instructions=destination/'准典使用说明.txt'
        if not instructions.exists():
            with instructions.open('x',encoding='utf-8') as stream:
                stream.write('仅上传本目录的脱敏成果。字典和事项备份留在本机。\n提问、文件名、追加材料也需要脱敏。\n附带 .ai.txt 包含脱敏文字及主体别名关系，请与成果一并提供给准典，或直接使用其文字。Excel 为静态值副本。\n请保留完整的〔类型_事项标识_编号〕占位符，不改写、不拆分；需要时原样复制。\n准典返回文件下载后在对应事项中还原。还原稿再次上传前需要重新脱敏。\n')
        self._state().setdefault('exports',[]).append({'document_id':doc['id'],'source_sha256':doc['original_hash'],'output_sha256':candidate['sha256'],'dictionary_version':candidate['dictionary_version']})
        doc['status']='exported'; self._save()
        return {**self.snapshot(),'exported_path':str(target)}

    def restore(self,path,password=None):
        self._state(); folder=self.workspace.path/('restore-'+uuid.uuid4().hex); folder.mkdir()
        source=Path(path); local=folder/('input'+source.suffix.lower()); shutil.copyfile(source,local)
        doc=self._analyze(local,folder/'analysis',password,returning=True)
        edits=[]; errors=[]
        originals={entity['token']:entity for entity in self._state()['entities']}
        restore_values={token:entity['original'] for token,entity in originals.items()}
        for seg in doc['segments']:
            restored, changes, problems=restore_text(seg['text'],self._state()['entities'],values=restore_values)
            for change in changes:
                token=seg['text'][change['start']:change['end']]
                edits.append({**change,'segment_id':seg['id'],'scalar_type':originals.get(token,{}).get('scalar_type')})
            errors.extend(problems)
        if doc['kind']=='xlsx': errors.extend(i for i in doc.get('issues',[]) if i.get('blocking'))
        if errors:
            self.restored={'valid':False,'issues':errors,'pages':[],'text':'检测到未知占位符，未生成还原文件。'}
            return {**self.snapshot(),'restored':self.restored}
        if doc['kind'] in {'pdf','image'}:
            from docx import Document
            target=folder/'还原结果.docx'; out=Document()
            for seg in doc['segments']:
                text=apply_edits(seg['text'],[e for e in edits if e['segment_id']==seg['id']]); out.add_paragraph(text)
            out.save(target)
            warnings=['返回 PDF/图片已转换为 Word，原扫描版式不保留。']
        else:
            suffix={'docx':'.docx','xlsx':'.xlsx','text':'.txt'}[doc['kind']]; target=folder/('还原结果'+suffix)
            result=self._write(doc,edits,target,folder,restoring=True); warnings=result.get('warnings',[])
        analysis=self._analyze(target,folder/'preview',returning=True)
        self.restored={'path':str(target),'kind':analysis['kind'],'pages':analysis.get('pages',[]),'segments':analysis['segments'],'text':'\n'.join(s['text'] for s in analysis['segments']),'issues':[],'valid':True,'warnings':warnings,'restored_count':len(edits),'sha256':digest(target)}
        return {**self.snapshot(),'restored':self.restored}

    def save_restored(self,destination_dir):
        if not self.restored or not self.restored.get('valid'): raise RedactorError('restore','请先生成并核对还原预览。')
        if digest(self.restored['path'])!=self.restored['sha256']: raise RedactorError('changed','还原文件已改变，请重新生成。')
        dest=local_restore_destination(destination_dir); dest.mkdir(parents=True,exist_ok=True)
        target=dest/Path(self.restored['path']).name
        if target.exists(): raise RedactorError('exists','同名还原文件已存在，请选择其他目录。')
        shutil.copyfile(self.restored['path'],target)
        return {**self.snapshot(),'restored_path':str(target)}

    def backup(self,destination_path):
        self._state(); self.vault.backup(destination_path)
        return {**self.snapshot(),'backup_path':str(destination_path)}

    def snapshot(self):
        resources=self.resource_snapshot()
        if not self.vault: return {'project':None,'documents':[],'entities':[],'resources':resources}
        state=self._state()
        result={'project':{k:state[k] for k in ['id','name','revision']},'documents':copy.deepcopy(state['documents']),'entities':copy.deepcopy(state['entities']),'resources':resources,'policy':state['policy']}
        result['project']['path']=str(self.vault.path/'project.zdv')
        if isinstance(state.get('review_position'),dict):
            result['project']['review_position']=dict(state['review_position'])
        if getattr(self, '_history_warning', ''):
            result['project']['history_warning'] = self._history_warning
        from .review_audit import checks
        cache = self.__dict__.setdefault('_review_cache', {})
        split = frozenset(e['original'] for e in state['entities'] if e.get('split') and not e.get('inactive'))
        for doc in result['documents']:
            key = (doc.get('revision'), (doc.get('candidate') or {}).get('sha256'),
                   doc.get('needs_detection'), split, repr((doc.get('candidate') or {}).get('issues',[])))
            cached = cache.get(doc['id'])
            if not cached or cached[0] != key:
                cached = cache[doc['id']] = (key, checks(doc,state['entities']))
            doc['review_checks'] = copy.deepcopy(cached[1])
        if self.restored: result['restored']=self.restored
        return result

    def close(self):
        if hasattr(self,'has'):self.has.close()
        self._review_cache = {}
        if self.vault: self.vault.close(); self.vault=None
        self.workspace.close()
