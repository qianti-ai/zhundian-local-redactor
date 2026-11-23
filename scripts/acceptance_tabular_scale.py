"""Reproducible synthetic 50-file and 50,000-cell acceptance run.

Runs the real Engine, installed offline NER, exporters and re-open checks. No
network, Office automation or mocks. Outputs measurements, never source text.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import openpyxl
import psutil
from local_redactor.engine import Engine


class MemorySampler:
    def __init__(self):
        self.stop = threading.Event()
        self.peak = 0
        self.samples = 0
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        process = psutil.Process()
        while not self.stop.is_set():
            total = 0
            for member in [process, *process.children(recursive=True)]:
                try:
                    total += member.memory_info().rss
                except psutil.Error:
                    pass
            self.peak = max(self.peak, total)
            self.samples += 1
            self.stop.wait(0.2)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resources", type=Path, default=ROOT / "resources")
    parser.add_argument("--report", type=Path, default=ROOT / "artifacts" / "tabular-scale.json")
    args = parser.parse_args()
    report = {
        "schema": 1,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "status": "running",
        "synthetic_only": True,
        "environment": {"platform": platform.platform(), "python": sys.version.split()[0],
                        "logical_cpus": os.cpu_count(), "ram_bytes": psutil.virtual_memory().total},
        "method": {"engine_instances": 1, "runtime_instances": 1,
                   "rss_sampling_interval_seconds": 0.2, "rss_scope": "process and descendants",
                   "ui_responsiveness_measured": False, "network_isolation_measured": False,
                   "note": "Command API run on development Windows, not a clean-PC or interactive UI test."},
        "text_batch": {"files": 50, "identical_body": True,
                       "body_description": "Fictional two-party legal text; two distinct phones sharing final four digits; names, organization, date and amount."},
        "workbook": {"nonempty_cells": 50000, "sheets": 4, "rows_per_sheet": 1250,
                     "columns_per_sheet": 10, "hidden_sheets": 1,
                     "hidden_rows": ["2:20 per sheet"], "hidden_columns": ["B:C per sheet"],
                     "columns": ["row number", "repeated fictional person", "numeric phone A",
                                 "numeric phone B", "repeated fictional organization", "reserved .invalid email",
                                 "date scalar", "numeric amount", "explicitly labelled fictional detailed address", "status text"],
                     "unique_sensitive_values": "small repeated set; not 50,000 unique entities",
                     "formulas": 0, "images": 0, "comments": 0,
                     "scope_note": "Full-value throughput and hidden-cell coverage; not detection accuracy. Formula/image edge cases are tested separately.",
                     "preliminary_observation": "An initial unlabelled fictional address produced inconsistent NER spans across inference windows; residual validation blocked export as intended. This measured fixture uses an explicit address label."},
        "phases": {}, "checks": {},
    }

    def save():
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    @contextmanager
    def phase(name):
        print(name, flush=True)
        started = time.perf_counter()
        try:
            yield
        finally:
            report["phases"][name] = {"seconds": round(time.perf_counter() - started, 3)}
            save()

    total_start = time.perf_counter()
    save()
    with MemorySampler() as memory:
        try:
            with tempfile.TemporaryDirectory(prefix="zd-tabular-scale-") as scratch_name:
                scratch = Path(scratch_name)
                with phase("build_synthetic_inputs"):
                    body = "原告：张三，手机13812345678；被告：李四，手机13899995678。合同主体为杭州示例科技有限公司。金额1234.50元，日期2026年11月12日。"
                    sources = []
                    for index in range(50):
                        path = scratch / f"batch-{index+1:02}.txt"
                        path.write_text(body, encoding="utf-8")
                        sources.append(path)
                    workbook_path = scratch / "synthetic-50000-cells.xlsx"
                    workbook = openpyxl.Workbook()
                    workbook.remove(workbook.active)
                    for si in range(4):
                        sheet = workbook.create_sheet(f"台账{si+1}")
                        if si == 3:
                            sheet.sheet_state = "hidden"
                        sheet.column_dimensions.group("B", "C", hidden=True)
                        for row in range(1, 1251):
                            sheet.append([row, "张三", 13812345678, 13899995678,
                                          "杭州示例科技有限公司", "demo@example.invalid", date(2026, 11, 12),
                                          1234.50, "地址：杭州市示例路100号", "已付款"])
                            sheet.cell(row, 7).number_format = "yyyy-mm-dd"
                            sheet.cell(row, 8).number_format = "0.00"
                            if 2 <= row <= 20:
                                sheet.row_dimensions[row].hidden = True
                    workbook.save(workbook_path)
                    workbook.close()
                    report["workbook"]["input_sha256"] = hashlib.sha256(workbook_path.read_bytes()).hexdigest()
                    report["workbook"]["input_bytes"] = workbook_path.stat().st_size

                engine = None
                try:
                    with phase("initialize_engine_and_verify_resources"):
                        engine = Engine(scratch / "local", args.resources)
                        state = engine.create_project("规模验收虚构事项", "synthetic-scale-password")
                        assert state["resources"]["ready"], state["resources"]
                    with phase("text_import_50"):
                        for path in sources:
                            state = engine.import_file(path)
                        ids = [d["id"] for d in state["documents"]]
                        assert len(ids) == 50
                    with phase("text_detect_50"):
                        for ident in ids:
                            state = engine.detect(ident)
                    with phase("text_confirm_generate_export_50"):
                        for ident in ids:
                            engine.update_review(ident, {"confirm": True})
                            state = engine.generate(ident)
                            doc = next(d for d in state["documents"] if d["id"] == ident)
                            assert doc["candidate"]["valid"], doc["candidate"]["issues"]
                            state = engine.export(ident, scratch / "text-output")
                            exported = Path(state["exported_path"]).read_text(encoding="utf-8")
                            assert "13812345678" not in exported and "13899995678" not in exported
                        report["checks"]["text_all_50_exported"] = True
                        report["text_batch"]["dictionary_entities_after_batch"] = len(state["entities"])
                    with phase("xlsx_import_50000"):
                        state = engine.import_file(workbook_path)
                        ident = state["documents"][-1]["id"]
                        cells = [s for s in state["documents"][-1]["segments"] if s.get("location", {}).get("cell") and ":cell:" in s["id"]]
                        assert len(cells) == 50000, len(cells)
                        report["checks"]["xlsx_imported_cells"] = len(cells)
                    with phase("xlsx_detect_50000"):
                        state = engine.detect(ident)
                        report["workbook"]["finding_count"] = len(state["documents"][-1]["findings"])
                        report["workbook"]["dictionary_entities_after_detection"] = len(state["entities"])
                    with phase("xlsx_confirm_generate_validate"):
                        engine.update_review(ident, {"confirm": True})
                        state = engine.generate(ident)
                        candidate = state["documents"][-1]["candidate"]
                        assert candidate["valid"], candidate["issues"]
                    with phase("xlsx_export_and_independent_reopen"):
                        state = engine.export(ident, scratch / "xlsx-output")
                        output = Path(state["exported_path"])
                        check = openpyxl.load_workbook(output, data_only=False, read_only=False)
                        count = 0
                        for si, sheet in enumerate(check):
                            for row in sheet.iter_rows():
                                for cell in row:
                                    if cell.value is not None:
                                        count += 1
                                        assert cell.data_type != "f"
                                        assert "13812345678" not in str(cell.value)
                                        assert "13899995678" not in str(cell.value)
                                assert row[0].value == row[0].row
                                assert row[7].value == 1234.5
                            assert sheet.max_row == 1250 and sheet.max_column == 10
                        assert check.worksheets[3].sheet_state == "hidden"
                        assert count == 50000, count
                        check.close()
                        report["checks"].update(xlsx_output_nonempty_cells=count, xlsx_all_numeric_phones_removed=True,
                                                xlsx_no_formulas=True, xlsx_numbers_preserved=True, hidden_sheet_retained=True)
                        report["workbook"]["output_bytes"] = output.stat().st_size
                    with phase("encrypted_project_reopen"):
                        project = state["project"]["path"]
                        state = engine.open_project(project, "synthetic-scale-password")
                        assert len(state["documents"]) == 51
                        assert len([s for s in state["documents"][-1]["segments"] if ":cell:" in s["id"]]) == 50000
                        report["checks"]["all_documents_reopen"] = True
                    report["status"] = "passed"
                finally:
                    if engine is not None:
                        engine.close()
        except Exception as exc:
            report["status"] = "failed"
            report["error"] = {"type": type(exc).__name__, "message": str(exc)}
            raise
        finally:
            report["elapsed_seconds"] = round(time.perf_counter() - total_start, 3)
            report["peak_process_tree_rss_bytes"] = memory.peak
            report["rss_samples"] = memory.samples
            report["finished_utc"] = datetime.now(timezone.utc).isoformat()
            save()
            print(json.dumps({"status": report["status"], "seconds": report["elapsed_seconds"],
                              "peak_rss_mb": round(memory.peak / 1024**2, 1)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
