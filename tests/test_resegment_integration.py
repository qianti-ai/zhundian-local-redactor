"""Reported merged-institution correction through actual Word export/restore."""
import copy
from pathlib import Path

from docx import Document
from docx.shared import Pt

from local_redactor.engine import Engine
from local_redactor.mapping import restore_text
from local_redactor.office import office_text
from local_redactor.review_locations import finding_rects


JOINED='示例理工大学星海知库'


class ReportedMergedPrediction:
    """Deterministically reproduce the reported bad prediction, not NER quality."""
    def find_many(self,segments,policy):
        result={}
        for segment in segments:
            start=segment['text'].find(JOINED)
            result[segment['id']]=[] if start<0 else [{
                'start':start,'end':start+len(JOINED),'original':JOINED,
                'kind':'organization','confidence':.9}]
        return result


def test_cancel_split_real_word_and_restore_survive_redetection_and_reopen(tmp_path):
    source=tmp_path/'机构边界测试.docx'
    word=Document();word.styles['Normal'].font.name='Microsoft YaHei'
    word.styles['Normal'].font.size=Pt(16)
    paragraph=word.add_paragraph('参考机构：')
    paragraph.add_run('示例理工大学').bold=True
    paragraph.add_run('星海知库').italic=True
    paragraph.add_run('。')
    word.save(source)
    resources=Path(__file__).resolve().parents[1]/'resources'
    engine=Engine(tmp_path/'app',resources)
    try:
        engine.create_project('机构边界修正测试','synthetic-password')
        engine.import_file(source)
        doc=engine._state()['documents'][0];ident=doc['id']
        engine.detector=ReportedMergedPrediction();engine.detect(ident)
        merged=next(f for f in doc['findings'] if f['original']==JOINED)
        old_entity=next(e for e in engine._state()['entities'] if e['id']==merged['entity_id'])
        engine.update_review(ident,{'finding_id':merged['id'],'enabled':False})
        engine.update_review(ident,{'replace_finding':{'finding_id':merged['id'],'parts':[
            {'start':0,'end':6,'kind':'organization'},
            {'start':6,'end':10,'kind':'organization'}]}})
        active=[f for f in doc['findings'] if f['enabled']]
        assert [f['original'] for f in active]==['示例理工大学','星海知库']
        assert all(finding_rects(doc,f) for f in active)
        corrected_ids=[f['id'] for f in active]
        engine.detect(ident)  # Same bad automatic result must not undo the correction.
        assert [f['id'] for f in doc['findings'] if f['enabled']]==corrected_ids
        engine.update_review(ident,{'confirm':True})
        candidate=engine.generate(ident)['documents'][0]['candidate']
        assert candidate['valid'],candidate['issues']
        extracted='\n'.join(office_text(Path(candidate['path'])))
        entities={e['id']:e for e in engine._state()['entities']}
        for finding in active:
            assert finding['original'] not in extracted
            assert entities[finding['entity_id']]['token'] in extracted
        output=engine.export(ident,tmp_path/'export')['exported_path']
        result=engine.restore(output)['restored']
        assert result['valid'] and JOINED in result['text']
        historical,_,problems=restore_text(old_entity['token'],engine._state()['entities'])
        assert historical==JOINED and not problems
        project=engine.snapshot()['project']['path']
        before=copy.deepcopy(doc['findings'])
        engine.open_project(project,'synthetic-password')
        assert engine._document(ident)['findings']==before
    finally:
        engine.close()
