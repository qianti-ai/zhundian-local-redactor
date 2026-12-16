"""Strictly local component runtime. Provisioning is a separate build-time step."""
from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid

from PIL import Image

from .errors import RedactorError
from .platform_paths import bundled_resources, cache_home, soffice_candidates


_COMPONENTS = ('fonts', 'ocr', 'ner', 'libreoffice')
_OFFICE_THREADS = 4


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


class Runtime:
    def __init__(self, root: Path | None = None):
        self.root = Path(root or os.environ.get('ZD_REDACTOR_RESOURCES') or bundled_resources()).resolve()
        self._ocr = None
        self._verified: dict[str, list[Path]] = {}
        self._errors: dict[str, tuple[str, str]] = {}
        self._manifest_cache = None
        self._guard = threading.Lock()
        self._checks = {name: threading.Lock() for name in _COMPONENTS}
        self._stop = threading.Event()
        # LibreOffice still hits Windows MAX_PATH for deeply nested profile/input paths.
        # Conversion scratch is deliberately short, private, and independent of project names.
        from .storage import clean_sessions
        self._conversion_root = (cache_home() / 'conversion').resolve()
        clean_sessions(self._conversion_root)

    def stop_checks(self):
        """Called once when the owning worker is shutting down."""
        self._stop.set()

    def _reset_manifest(self):
        self._manifest_cache = None
        self._verified.clear()
        self._errors.clear()

    def _manifest(self):
        """Caller holds _guard. Each new manifest starts a fresh in-memory generation."""
        manifest_path = self.root / 'manifest.json'
        try:
            stat = manifest_path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino, stat.st_ctime_ns)
            if self._manifest_cache is None or self._manifest_cache[0] != stamp:
                self._reset_manifest()
                files = json.loads(manifest_path.read_text(encoding='utf-8-sig'))['files']
                if not isinstance(files, dict):
                    raise ValueError('invalid resource manifest')
                self._manifest_cache = (stamp, files)
            return self._manifest_cache
        except FileNotFoundError:
            self._reset_manifest()
            raise RedactorError('assets_missing', '离线资源清单缺失，请使用完整离线包。') from None
        except (KeyError, TypeError, ValueError, OSError):
            self._reset_manifest()
            raise RedactorError('assets_invalid', '离线资源清单无效，请重新获取完整离线包。') from None

    def _check_files(self, component, files):
        entries = sorted((k, v) for k, v in files.items() if k.startswith(component + '/'))
        if not entries:
            raise ValueError('component not in manifest')

        def check_batch(batch):
            paths = []
            for name, expected in batch:
                if self._stop.is_set():
                    raise RedactorError('cancelled', '已停止资源检查。')
                path = (self.root / name).resolve()
                if not path.is_relative_to(self.root) or not path.is_file():
                    raise ValueError('missing file')
                if isinstance(expected, dict):
                    expected = expected['sha256']
                if not isinstance(expected, str) or _sha256(path).lower() != expected.lower():
                    raise ValueError('hash mismatch')
                paths.append(path)
            return paths

        if component != 'libreoffice' or len(entries) < 32:
            return check_batch(entries)
        # Small batches keep disk I/O bounded and preserve manifest order.
        batches = (entries[i:i + 32] for i in range(0, len(entries), 32))
        with ThreadPoolExecutor(max_workers=_OFFICE_THREADS, thread_name_prefix='office-check') as pool:
            return [path for batch in pool.map(check_batch, batches) for path in batch]

    def _verify(self, component: str) -> list[Path]:
        # First use joins the same check as warm-up. A slow converter never holds
        # the manifest lock while reading files or delays an unrelated model.
        with self._checks[component]:
            with self._guard:
                generation = self._manifest()
                if component in self._verified:
                    return self._verified[component]
                if component in self._errors:
                    raise RedactorError(*self._errors[component])
            try:
                paths = self._check_files(component, generation[1])
                if component == 'libreoffice':
                    self._checked_office(paths)
            except RedactorError as exc:
                error = (exc.code, exc.message)
            except (ValueError, KeyError, OSError, RuntimeError, TypeError):
                error = ('assets_invalid', f'{component} 离线资源不完整或校验失败，请重新获取完整离线包。')
            else:
                error = None
            with self._guard:
                if self._manifest() is not generation:
                    raise RedactorError('assets_changed', '校验期间离线资源清单发生变化，请重新检查。')
                if error:
                    self._errors[component] = error
                    raise RedactorError(*error)
                self._verified[component] = paths
                return paths

    def status(self, refresh: bool = False) -> dict:
        """Explicit full validation, also used by packaged release tests."""
        if refresh:
            with self._guard:
                self._reset_manifest()
        for name in _COMPONENTS:
            if self._stop.is_set():
                break
            try:
                self._verify(name)
            except RedactorError:
                pass  # Report all failed components together.
        return self.resource_snapshot()

    def resource_snapshot(self) -> dict:
        """Observe progress without scheduling or waiting for a digest."""
        components = {}
        with self._guard:
            try:
                self._manifest()
            except RedactorError as exc:
                components = {name: {'ready': False, 'message': exc.message} for name in _COMPONENTS}
            else:
                for name in _COMPONENTS:
                    if name in self._verified:
                        components[name] = {'ready': True, 'message': '已校验'}
                    elif name in self._errors:
                        components[name] = {'ready': False, 'message': self._errors[name][1]}
                    else:
                        components[name] = {'ready': False, 'pending': True, 'message': '等待校验完成'}
        for name, module in [('pdfium', 'pypdfium2'), ('ocr_runtime', 'rapidocr_onnxruntime')]:
            ready = importlib.util.find_spec(module) is not None
            components[name] = {'ready': ready, 'message': '已安装' if ready else '离线运行依赖缺失'}
        return {'ready': all(c['ready'] for c in components.values()),
                'pending': any(c.get('pending') for c in components.values()), 'components': components}

    def font_path(self) -> Path:
        files = self._verify('fonts')
        preferred = self.root / 'fonts' / 'NotoSansSC-Regular.ttf'
        if preferred in files:
            return preferred
        for file in files:
            if file.suffix.lower() == '.ttf':
                return file
        raise RedactorError('font_missing', '离线中文字体缺失。')

    def ocr(self, image: Image.Image) -> list[dict]:
        self._verify('ocr')
        if self._ocr is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
                model_dir = self.root / 'ocr'
                det = next(model_dir.glob('*det*.onnx'))
                rec = next(model_dir.glob('*rec*.onnx'))
                cls = next(model_dir.glob('*cls*.onnx'))
                class PositionedOCR(RapidOCR):
                    # RapidOCR 1.4.4 corrects upside-down crops before recognition
                    # but maps its word boxes as if the crop were still upright.
                    # Drop just those unsafe offsets before score filtering.
                    def get_final_res(self, dt_boxes, cls_res, rec_res, *timings):
                        if rec_res and cls_res:
                            rec_res = [list(row[:2]) if '180' in str(angle) else row
                                       for row, (angle, _) in zip(rec_res, cls_res, strict=True)]
                        return super().get_final_res(dt_boxes, cls_res, rec_res, *timings)

                self._ocr = PositionedOCR(det_model_path=str(det), rec_model_path=str(rec),
                                     cls_model_path=str(cls), det_use_cuda=False,
                                     rec_use_cuda=False, cls_use_cuda=False,
                                     intra_op_num_threads=2, inter_op_num_threads=1,
                                     print_verbose=False)
            except (ImportError, StopIteration):
                raise RedactorError('ocr_missing', '离线 OCR 模型或运行组件缺失。') from None
            except Exception:
                raise RedactorError('ocr_start', '本地 OCR 启动失败，请检查离线资源。') from None
        try:
            import numpy as np
            from .ocr_geometry import positioned_records
            pixels = np.asarray(image.convert('RGB'))
            try:
                result, _ = self._ocr(pixels, return_word_box=True)
            except (IndexError, ValueError, ZeroDivisionError, OverflowError):
                # A degenerate crop can prevent per-glyph projection. Retain
                # the line only, with an explicit manual-review signal.
                result, _ = self._ocr(pixels)
            return positioned_records(result or [], pixels)
        except Exception:
            raise RedactorError('ocr_failed', '本页 OCR 处理失败，文件未完成。') from None

    def recover_ocr(self, image, records, excluded):
        """Use the same already verified OCR engine for missed text strips."""
        from .ocr_recovery import recover
        try:
            return recover(self._ocr, image, records, excluded)
        except RedactorError:
            raise
        except Exception:
            raise RedactorError('ocr_failed','本页漏行补查未完成，请重新识别。') from None

    def _soffice(self) -> Path:
        candidates = soffice_candidates(self.root)
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return candidates[0]

    def _checked_office(self, paths):
        executable = self._soffice()
        if not executable.is_file() or executable.resolve() not in paths:
            raise RedactorError('office_missing', '文档转换组件缺失或不在校验清单中。')
        if os.name != 'nt' and not os.access(executable, os.X_OK):
            raise RedactorError('office_permissions', '本地转换组件没有执行权限，请重新获取完整安装包。')
        return executable

    def convert_office(self, source: Path, output_dir: Path, extension: str = 'pdf',
                       password: str | None = None) -> Path:
        executable = self._checked_office(self._verify('libreoffice'))
        if extension not in ('pdf', 'docx', 'xlsx'):
            raise RedactorError('conversion_type', '不支持的本地转换格式。')
        source, output_dir = Path(source).resolve(), Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        from .storage import restrict, lock_file
        scratch = self._conversion_root / uuid.uuid4().hex[:10]
        scratch.mkdir(mode=0o700)
        conversion_lock = lock_file(scratch / 'session.lock')
        try:
            restrict(scratch)
        except BaseException:
            conversion_lock.close()
            shutil.rmtree(scratch, ignore_errors=True)
            raise
        profile = scratch / 'profile'
        (profile / 'user').mkdir(parents=True)
        # A dedicated profile never inherits user's add-ins, macros, accounts or update settings.
        (profile / 'user' / 'registrymodifications.xcu').write_text('''<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="FirstRun" oor:op="fuse"><value>false</value></prop></item>
<item oor:path="/org.openoffice.Office.Jobs/Jobs/org.openoffice.Office.Jobs:Job['UpdateCheck']/Arguments"><prop oor:name="AutoCheckEnabled" oor:op="fuse"><value>false</value></prop></item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>2</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>2</value></prop></item>
</oor:items>''', encoding='utf-8')
        (scratch / 'input').mkdir()
        (scratch / 'output').mkdir()
        input_file = scratch / 'input' / ('input' + source.suffix.lower())
        try:
            if password:
                try:
                    import msoffcrypto
                    with source.open('rb') as inp, input_file.open('wb') as out:
                        office = msoffcrypto.OfficeFile(inp)
                        office.load_key(password=password)
                        office.decrypt(out)
                except ImportError:
                    raise RedactorError('password_component', '加密 Office 解密组件缺失。') from None
                except Exception:
                    raise RedactorError('password_invalid', '无法解密此文件，请检查密码和文件格式。') from None
            else:
                shutil.copyfile(source, input_file)
            filter_name = {'docx': 'Office Open XML Text', 'xlsx': 'Calc MS Excel 2007 XML',
                           'pdf': 'calc_pdf_Export' if source.suffix.lower() in ('.xls', '.xlsx') else 'writer_pdf_Export'}[extension]
            args = [str(executable), f'-env:UserInstallation={profile.as_uri()}',
                    '--headless', '--nologo', '--nodefault', '--norestore', '--nolockcheck',
                    '--convert-to', f'{extension}:{filter_name}', '--outdir', str(scratch / 'output'), str(input_file)]
            env = os.environ.copy()
            # The frozen Python app's dynamic-library settings must not leak
            # into the separate, self-contained LibreOffice process.
            for name in ('DYLD_LIBRARY_PATH', 'DYLD_FRAMEWORK_PATH', 'DYLD_FALLBACK_LIBRARY_PATH',
                         'QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH', 'PYTHONHOME', 'PYTHONPATH'):
                env.pop(name, None)
            # Embedded Python otherwise writes path-bearing caches into the
            # bundled LibreOffice installation on the first conversion.
            env.update({'SAL_DISABLE_OPENCL': '1', 'SAL_USE_VCLPLUGIN': 'svp',
                        'PYTHONDONTWRITEBYTECODE': '1'})
            # Network resources are never fetched intentionally; proxy guards prevent accidental HTTP fetches.
            env.update({'http_proxy': 'http://127.0.0.1:9', 'https_proxy': 'http://127.0.0.1:9',
                        'HTTP_PROXY': 'http://127.0.0.1:9', 'HTTPS_PROXY': 'http://127.0.0.1:9', 'NO_PROXY': ''})
            process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, env=env,
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            job = None
            try:
                if os.name == 'nt':
                    from .worker import WindowsJob
                    job = WindowsJob(process.pid)
                process.communicate(timeout=180)
            finally:
                if job:
                    job.close()
                if process.poll() is None:
                    try:
                        if os.name != 'nt':
                            from .worker import terminate_posix_tree
                            terminate_posix_tree(process.pid)
                    finally:
                        if process.poll() is None:
                            process.kill()
                        process.wait(timeout=10)
            converted = scratch / 'output' / ('input.' + extension)
            if process.returncode or not converted.is_file() or converted.stat().st_size == 0:
                raise RedactorError('conversion_failed', '本地转换失败。文件可能加密、损坏或包含不支持的内容。')
            target = output_dir / (uuid.uuid4().hex + '.' + extension)
            shutil.copyfile(converted, target)
            return target
        except subprocess.TimeoutExpired:
            raise RedactorError('conversion_timeout', '本地转换超时，文件未完成；可单独重试。') from None
        finally:
            conversion_lock.close()
            if scratch.resolve().parent == self._conversion_root:
                shutil.rmtree(scratch, ignore_errors=True)

    def render_pdf(self, path: Path, output_dir: Path, dpi: int = 120,
                   password: str | None = None) -> list[dict]:
        try:
            import pypdfium2 as pdfium
        except ImportError:
            raise RedactorError('pdf_runtime', 'PDF 离线渲染组件缺失。') from None
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        pages = []
        try:
            with pdfium.PdfDocument(str(path), password=password) as document:
                for index in range(len(document)):
                    with closing(document[index]) as page:
                        width_pt, height_pt = page.get_size()
                        bitmap = page.render(scale=dpi / 72)
                        try:
                            image = bitmap.to_pil().convert('RGB')
                            target = output_dir / f'page-{index + 1:06d}.png'
                            image.save(target, format='PNG')
                            pages.append({'path': str(target), 'width': image.width, 'height': image.height,
                                          'width_pt': width_pt, 'height_pt': height_pt, 'dpi': dpi})
                        finally:
                            bitmap.close()
            return pages
        except Exception as exc:
            if 'password' in str(exc).lower():
                raise RedactorError('password_required', 'PDF 已加密，请输入正确密码。') from None
            raise RedactorError('pdf_render', 'PDF 页面渲染失败，文件未完成。') from None
