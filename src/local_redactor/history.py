"""Per-directory, account-protected labels for local vaults. Never unlock a vault here."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import time
import uuid

from . import history_crypto
from .storage import MAGIC, restrict

_CODE = re.compile(r'[0-9a-f]{32}')
_MAX_BYTES = 64 * 1024
_WARNING = '事项已打开，但本机未能记住名称。下次可按编号和时间查找。'


def _link(path: Path):
    return path.is_symlink() or path.is_junction()


def _context(code: str, salt: bytes):
    # A restored copy retains its original project ID and salt, but lives in a
    # new folder. Never let copies overwrite one another's labels.
    return b'Zhundian/history/v1/' + code.encode('ascii') + salt


def _read_label(file: Path, entry: dict):
    if _link(file):
        raise ValueError('unexpected link')
    try:
        with file.open('rb') as stream:
            data = stream.read(_MAX_BYTES + 1)
    except FileNotFoundError:
        return
    if not data:  # Local opt-out. Never infer consent on an automatic reopen.
        entry['remember'] = False
        return
    if len(data) > _MAX_BYTES:
        raise ValueError('invalid label')
    with Path(entry['path']).open('rb') as stream:
        header = stream.read(24)
    if len(header) != 24 or not header.startswith(MAGIC):
        raise ValueError('invalid vault')
    raw = history_crypto.unprotect(data, _context(entry['code'], header[8:]))
    label = json.loads(raw)
    name, count, ident, used = (label[key] for key in ('name', 'count', 'project_id', 'last_used'))
    if not (isinstance(name, str) and name.strip() and type(count) is int and count >= 0
            and _CODE.fullmatch(ident) and math.isfinite(used) and 0 < used < 253402214400):
        raise ValueError('invalid label')
    entry.update(name=name, count=count, project_id=ident, last_used=max(used, entry['last_used']))


class History:
    def __init__(self, base):
        self.projects = Path(base).absolute() / 'projects'
        self.directory = self.projects.parent / 'history'

    def list_projects(self):
        items = []
        unavailable = False
        try:
            if _link(self.projects):
                return dict(items=[], unavailable=True)
            folders = list(self.projects.iterdir())
        except FileNotFoundError:
            return dict(items=[], unavailable=False)
        except OSError:
            return dict(items=[], unavailable=True)
        for folder in folders:
            if not _CODE.fullmatch(folder.name):
                continue
            path = folder / 'project.zdv'
            try:
                if _link(folder) or not folder.is_dir() or _link(path) or not path.is_file():
                    continue
                saved = path.stat().st_mtime
            except OSError:
                unavailable = True
                continue
            entry = dict(path=str(path), code=folder.name, project_id='', name='',
                         last_used=saved, count=None, remember=True)
            try:
                if _link(self.directory):
                    raise ValueError('unexpected link')
                _read_label(self.directory / (folder.name + '.recent'), entry)
            except Exception:
                # Labels are disposable. An unavailable OS store or damaged
                # entry must not lock out this vault or conceal other projects.
                unavailable = True
            items.append(entry)
        items.sort(key=lambda x: (-x['last_used'], x['code']))
        return dict(items=items, unavailable=unavailable)

    def record(self, vault, remember):
        """Return a user-safe warning on cache errors, independently of vault saves."""
        folder = vault.path.absolute()
        code = folder.name
        if folder.parent != self.projects or not _CODE.fullmatch(code):
            return '此事项位于默认目录外。下次请再次浏览打开。'
        try:
            if _link(folder) or _link(self.projects) or _link(self.directory):
                raise ValueError('unexpected link')
            if not self.directory.exists():
                self.directory.mkdir(mode=0o700, exist_ok=True)
                restrict(self.directory)
            target = self.directory / (code + '.recent')
            if _link(target):
                raise ValueError('unexpected link')
            if remember is None:
                # Only a previously remembered entry may be refreshed during
                # a worker restart. An explicit unlock can opt in or out.
                if not target.is_file() or target.stat().st_size == 0:
                    return ''
                remember = True
            encrypted = b''
            if remember:
                state = vault.data
                fields = dict(project_id=state['id'], name=state['name'],
                              count=len(state['documents']), last_used=time.time())
                raw = json.dumps(fields, ensure_ascii=False).encode('utf8')
                if len(raw) > _MAX_BYTES:
                    raise ValueError('oversized label')
                encrypted = history_crypto.protect(raw, _context(code, vault.salt))
                if not encrypted or len(encrypted) > _MAX_BYTES:
                    raise ValueError('invalid label')
            tmp = self.directory / (uuid.uuid4().hex + '.tmp')
            try:
                with tmp.open('xb') as stream:
                    stream.write(encrypted)
                os.replace(tmp, target)
            finally:
                tmp.unlink(missing_ok=True)
        except Exception:
            if remember is False:
                return '未能清除本机记住的名称，请检查目录权限后重新打开并取消记名。'
            return _WARNING
        return ''
