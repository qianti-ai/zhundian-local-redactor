"""Exercise the real Windows CMD entry, including its required line endings."""
import json
import os
from pathlib import Path
import subprocess
import time

import pytest


ROOT=Path(__file__).resolve().parents[1]
LAUNCHER=ROOT/'启动源码版.cmd'


def test_cmd_launcher_has_windows_line_endings():
    content=LAUNCHER.read_bytes()
    assert not content.startswith(b'\xef\xbb\xbf')
    assert b'\r\n' in content
    assert b'\n' not in content.replace(b'\r\n',b'')


@pytest.mark.skipif(os.name!='nt',reason='Windows CMD launcher')
def test_actual_cmd_starts_source_gui_and_worker(tmp_path):
    if not (ROOT/'.venv/Scripts/pythonw.exe').is_file():
        pytest.skip('Source runtime not provisioned')
    destination=tmp_path/'cmd smoke'
    command=f'""{LAUNCHER}" --gui-smoke-test "{destination}""'
    # Pass CMD's /c expression verbatim; list2cmdline would escape its quotes
    # using C-runtime rules, which CMD does not implement.
    executable=subprocess.list2cmdline([os.environ.get('COMSPEC','cmd.exe')])
    result=subprocess.run(executable+' /d /s /c '+command,
                          cwd=tmp_path,capture_output=True,timeout=20,creationflags=0x08000000)
    assert result.returncode==0,result.stderr.decode(errors='replace')
    report=destination/'gui-smoke.json'
    deadline=time.monotonic()+15
    while not report.exists() and time.monotonic()<deadline:
        time.sleep(.1)
    assert report.is_file(),'CMD returned without starting the GUI diagnostic'
    data=json.loads(report.read_text(encoding='utf-8'))
    assert data['passed'],data
    assert data['window_title']=='准典 · 本地脱敏 · 开源版（试用）'
