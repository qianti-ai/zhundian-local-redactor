# Local redactor module contracts

All modules are independent of the parent application. Python 3.12. No runtime networking. JSON-serializable dictionaries at process boundaries. Modules raise `RedactorError(code, message)` (user-safe message) on failure. Never log original content/passwords.

## Document representation
`{"id": uuidhex, "kind": "docx"|"xlsx"|"pdf"|"image"|"text", "source_path": str, "segments": [{"id": str, "text": str, "location": dict}], "pages": [{"path": str, "width": int, "height": int}], "issues": [{"code": str,"message": str,"blocking": bool}], "metadata": dict}`.
Analyzer returns this dict without id (engine adds it). Segment IDs are stable for identical source bytes. Page paths are temporary PNG previews. Locations carry page (zero-based), bbox ([x0,y0,x1,y1] in rendered pixels), sheet/cell or part/paragraph as applicable. DOCX/XLSX embedded-image segments use media/member identifiers and bbox, and cannot be silently omitted. Analyzer can block unsupported objects.

## Edits
`[{"segment_id": str,"start": int,"end": int,"replacement": str}]`. Offsets are Python Unicode character indices in original segment text. Nonoverlapping edits, applied simultaneously. `regions`: `[{"page": int,"bbox": [x0,y0,x1,y1]}]` (raster documents) or with `media` field for embedded media. Empty region means none. Exclusions handled before edits are generated.

## Office module (office.py)
`analyze_office(path: Path, work_dir: Path, runtime, password: str|None=None) -> dict` handles docx/xlsx (including encrypted OOXML via password), must include all text containers and embedded raster images or block.
`export_office(document: dict, edits: list, regions: list, output: Path, work_dir: Path, runtime, *, restoring: bool=False) -> dict` returns `{path: str, warnings: list[str]}`. DOCX outbound accepts existing revisions/removes old comments; restoring preserves return revisions/comments. XLSX outbound creates static workbook, formula without cache blocking. Reject unsupported embedded objects unless explicitly removed; no silent skip. Caller owns checking issues and final residual check.
`office_text(path: Path, *, include_metadata: bool=True) -> list[str]` independently extracts all text for residue validation, including XML attributes/metadata and hidden sheets.

## Raster/runtime module (raster.py, runtime.py)
`Runtime(root: Path|None=None)` resource directory defaults bundled resources or env ZD_REDACTOR_RESOURCES. Methods `status() -> dict` (components/ready), `ocr(image: PIL.Image.Image) -> list[{text,bbox,confidence}]`, `convert_office(source: Path, output_dir: Path, extension: str='pdf', password: str|None=None) -> Path`, `render_pdf(path: Path, output_dir: Path, dpi: int=120) -> list[page dict]`, `font_path() -> Path`. All downloads confined to build/provision scripts.
`analyze_raster(path: Path, work_dir: Path, runtime, password: str|None=None) -> dict` PDF/images; OCR every page including mixed content, all frames; no truncated processing. Native text can supplement OCR. Persist image previews at processing DPI (prefer 180 or 200) and work incrementally.
`export_raster(document: dict, edits: list, regions: list, output: Path, work_dir: Path, runtime) -> dict` raster rewrite at same DPI and sanitized searchable layer, no original PDF objects. Returns `{path: str,warnings:list[str]}`.

## Engine/UI contract (engine.py by root)
`Engine(base_dir: Path|None=None, resources: Path|None=None)`; `status()`, `create_project(name,password) -> dict`, `open_project(path,password) -> dict`, `import_file(path,password=None) -> dict`, `detect(document_id) -> dict`, `update_review(document_id, updates: dict) -> dict`, `generate(document_id) -> dict`, `export(document_id,destination_dir) -> dict`, `restore(path, password=None) -> dict`, `save_restored(destination_dir) -> dict`, `backup(destination_path)`, `snapshot() -> dict`, `close()`.
Snapshot `{project: {id,name,path,revision}, documents:[{id,name,kind,status,segments,pages,issues,findings,candidate}], entities:[{id,kind,original,token,enabled}], resources:dict}`. Findings `{id,segment_id,start,end,original,kind,entity_id,enabled,confidence}`. Candidate `{path,pages,text,valid,issues,revision}`.
Review updates: `{"finding_id":str,"enabled":bool}`; `{"add":{"segment_id":str,"start":int,"end":int,"kind":str}}`; `{"split":finding_id}`; `{"link":{"entity_id":str,"target_id":str}}`; `{"region":{...}}`; `{"policy":{"dates":bool,"amounts":bool,"regions":bool}}`; `{"confirm":true}`; `{"edit_text":{"segment_id":str,"text":str}}` for OCR correction (must preserve raw original for validation).
UI worker must call Engine methods in a spawned independent process, maintain unlocked Engine only in worker, communicate commands/results through multiprocessing queues. Cancel kills worker and reloads encrypted project with password kept only in UI memory. PyInstaller multiprocessing.freeze_support required. Snapshot raw text stays local; never pickle arbitrary input from disk. UI owns file pickers and secure password fields.

## Shared safety
`errors.py` defines RedactorError. `textops.py`: `apply_edits(text, edits)` returns simultaneously replaced text; edit records have start/end/replacement. Root supplies both. Display previews of actual generated files. Export must be blocked on failures, pending manual review, stale candidate or residuals. No production credentials or customer documents used by tests.

## v0.2 additive IPC
- create_project(name, password, profile="general") and update_review(id, {"policy":{"profile":...}}) select general, contract, litigation, finance, labor, or diligence. Changing profiles invalidates all affected previews.
- update_review(id, {"account_column":{"sheet_index":0,"column":1,"enabled":true}}) uses a zero-based sheet and one-based column, including hidden rows.
- Each document exposes risks with id, source, level, decision and location. update_review(id, {"risk_decision":{"ids":[...],"decision":"mask"|"keep"|"pending"}}) handles atomic decisions within one file. Pending high risks block confirmation, generation and export.
- resources.has reports optional readiness independently. enhance(id) uses a local worker and sends progress events with done/total. Results are anchored, uncommitted suggestions. Interrupted runs block export until retry or update_review(id, {"discard_enhancement":true}).
- Never reuse previous candidate files. Keep historical tokens for restoration, reanalyse affected originals on upgrade and explicitly review changed geometry.
