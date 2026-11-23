"""Actual 300-page repeated-layout synthetic scan acceptance; no OCR mocks."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import threading
import time

import psutil
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader

from local_redactor.raster import analyze_raster, export_raster
from local_redactor.runtime import Runtime


BASE = Path(__file__).resolve().parents[1]
PHONE = '13812345678'
TOKEN = '〔电话_SCALE_001〕'


class CountingRuntime(Runtime):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ocr_calls = 0
        self.started = time.perf_counter()

    def ocr(self, image):
        result = super().ocr(image)
        self.ocr_calls += 1
        if self.ocr_calls % 10 == 0:
            print(json.dumps({'stage': 'ocr', 'pages': self.ocr_calls,
                              'elapsed_s': round(time.perf_counter() - self.started, 1)}), flush=True)
        return result


def run(pages: int):
    artifact_dir = BASE / 'artifacts'
    work = BASE / 'build' / 'raster-scale'
    artifact_dir.mkdir(exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    runtime = CountingRuntime()
    peak = [0]
    running = threading.Event()
    running.set()
    process = psutil.Process()

    def monitor():
        while running.is_set():
            try:
                rss = process.memory_info().rss
                for child in process.children(recursive=True):
                    try:
                        rss += child.memory_info().rss
                    except psutil.Error:
                        pass
                peak[0] = max(peak[0], rss)
            except psutil.Error:
                pass
            time.sleep(.2)

    watcher = threading.Thread(target=monitor, daemon=True)
    watcher.start()
    timings = {}
    started = time.perf_counter()
    report = {'scenario': 'synthetic repeated layout; actual OCR on every A4 page; no mocks',
              'input_pages': pages, 'phone': PHONE, 'placeholder': TOKEN, 'passed': False}
    try:
        font_path = runtime.font_path()
        image = Image.new('RGB', (1240, 1754), 'white')
        draw = ImageDraw.Draw(image)
        title_font = ImageFont.truetype(str(font_path), 42)
        body_font = ImageFont.truetype(str(font_path), 34)
        draw.text((90, 100), '虚构扫描材料：规模验收', font=title_font, fill='black')
        draw.text((90, 220), '联系电话：' + PHONE, font=body_font, fill='black')
        draw.text((90, 300), '本页为合成材料，不含客户数据。', font=body_font, fill='black')
        image.save(work / 'source-page.png')
        source = work / 'input-300-scanned.pdf'
        pdf = canvas.Canvas(str(source), pagesize=(595.28, 841.89), pageCompression=1)
        for _ in range(pages):
            pdf.drawImage(ImageReader(image), 0, 0, width=595.28, height=841.89)
            pdf.showPage()
        pdf.save()
        t = time.perf_counter()
        document = analyze_raster(source, work / 'analyzed', runtime)
        timings['analyze_seconds'] = round(time.perf_counter() - t, 3)
        report['actual_analysis_ocr_calls'] = runtime.ocr_calls
        report['analyzed_pages'] = len(document['pages'])
        edits = []
        pages_with_phone = set()
        for segment in document['segments']:
            offset = 0
            while (pos := segment['text'].find(PHONE, offset)) >= 0:
                edits.append({'segment_id': segment['id'], 'start': pos, 'end': pos + len(PHONE),
                              'replacement': TOKEN})
                pages_with_phone.add(segment['location']['page'])
                offset = pos + len(PHONE)
        report['pages_with_detected_phone'] = len(pages_with_phone)
        report['edit_count'] = len(edits)
        if len(pages_with_phone) != pages or runtime.ocr_calls != pages:
            raise AssertionError('Not every scanned page was OCR processed and matched')
        print(json.dumps({'stage': 'export', 'pages': pages, 'edits': len(edits)}), flush=True)
        t = time.perf_counter()
        output = work / 'output-300-redacted.pdf'
        result = export_raster(document, edits, [], output, work / 'output-pages', runtime)
        timings['export_seconds'] = round(time.perf_counter() - t, 3)
        t = time.perf_counter()
        reader = PdfReader(output)
        texts = [page.extract_text() or '' for page in reader.pages]
        report['output_pages'] = len(reader.pages)
        report['original_phone_count_in_extracted_text'] = sum(text.count(PHONE) for text in texts)
        report['placeholder_count_in_extracted_text'] = sum(text.count(TOKEN) for text in texts)
        report['output_text_first_page'] = texts[0]
        report['output_text_last_page'] = texts[-1]
        report['sample_pixel_ocr'] = {}
        for pi in sorted({0, pages // 2, pages - 1}):
            with Image.open(result['pages'][pi]['path']) as raster:
                text = '\n'.join(rec['text'] for rec in runtime.ocr(raster))
            report['sample_pixel_ocr'][str(pi + 1)] = {'original_phone_present': PHONE in text, 'text': text}
        timings['verify_seconds'] = round(time.perf_counter() - t, 3)
        assert len(reader.pages) == pages
        assert report['original_phone_count_in_extracted_text'] == 0
        assert report['placeholder_count_in_extracted_text'] == pages
        assert not any(r['original_phone_present'] for r in report['sample_pixel_ocr'].values())
        report.update({'passed': True, 'input_bytes': source.stat().st_size,
                       'output_bytes': output.stat().st_size,
                       'input_path': str(source), 'output_path': str(output)})
    except Exception as exc:
        report['failure'] = f'{type(exc).__name__}: {exc}'
        raise
    finally:
        running.clear()
        watcher.join(timeout=1)
        timings['total_seconds'] = round(time.perf_counter() - started, 3)
        report.update({'timings': timings, 'peak_rss_bytes_including_children': peak[0],
                       'peak_rss_mib': round(peak[0] / 1024 ** 2, 2)})
        report_path = artifact_dir / 'raster-scale.json'
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({'report': str(report_path), 'passed': report['passed'],
                          'seconds': timings['total_seconds'], 'peak_mib': report['peak_rss_mib']}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--pages', type=int, default=300)
    run(parser.parse_args().pages)
