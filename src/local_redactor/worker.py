"""Trusted local IPC worker. No HTTP listener, network or application server."""
from __future__ import annotations

import multiprocessing as mp
import queue
import os
import signal
import threading
import subprocess
import uuid
from pathlib import Path


class WindowsJob:
    """A parent-owned kill-on-close job contains worker and converter descendants."""
    def __init__(self, pid):
        self.handle = None
        if os.name != 'nt':
            return
        import ctypes
        from ctypes import wintypes
        class BasicLimits(ctypes.Structure):
            _fields_ = [('process_time', ctypes.c_longlong), ('job_time', ctypes.c_longlong),
                        ('flags', wintypes.DWORD), ('minimum', ctypes.c_size_t),
                        ('maximum', ctypes.c_size_t), ('active', wintypes.DWORD),
                        ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD),
                        ('scheduling', wintypes.DWORD)]
        class IOCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in
                        ('read_ops', 'write_ops', 'other_ops', 'read_bytes', 'write_bytes', 'other_bytes')]
        class ExtendedLimits(ctypes.Structure):
            _fields_ = [('basic', BasicLimits), ('io', IOCounters),
                        ('process_memory', ctypes.c_size_t), ('job_memory', ctypes.c_size_t),
                        ('peak_process_memory', ctypes.c_size_t), ('peak_job_memory', ctypes.c_size_t)]
        api = ctypes.WinDLL('kernel32', use_last_error=True)
        api.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        api.CreateJobObjectW.restype = wintypes.HANDLE
        api.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        api.SetInformationJobObject.restype = wintypes.BOOL
        api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        api.OpenProcess.restype = wintypes.HANDLE
        api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        api.AssignProcessToJobObject.restype = wintypes.BOOL
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        api.CloseHandle.restype = wintypes.BOOL
        handle = api.CreateJobObjectW(None, None)
        if not handle:
            raise OSError('Cannot create local worker job')
        info = ExtendedLimits()
        info.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not api.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            api.CloseHandle(handle)
            raise OSError('Cannot protect local worker job')
        process = api.OpenProcess(0x0100 | 0x0001, False, pid)
        if not process:
            api.CloseHandle(handle)
            raise OSError('Cannot attach local worker job')
        try:
            if not api.AssignProcessToJobObject(handle, process):
                api.CloseHandle(handle)
                raise OSError('Cannot assign local worker job')
        finally:
            api.CloseHandle(process)
        self.api, self.handle = api, handle

    def close(self):
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None

METHODS = frozenset({
    'status', 'create_project', 'open_project', 'list_projects', 'import_file', 'import_text', 'detect',
    'update_review', 'generate', 'export', 'restore', 'save_restored',
    'backup', 'snapshot', 'close', 'recalculate', 'detect_visuals', 'prepare_review', 'save_position', 'enhance',
})


def terminate_posix_tree(pid: int):
    """Stop a timed-out converter and descendants without a psutil dependency.

    Converters inherit their worker's process group so cancelling that group
    also stops them. For an individual conversion timeout, freeze its subtree
    before enumerating descendants to prevent a launcher forking during cleanup.
    """
    stopped = {pid}

    def send(target, sig):
        try:
            os.kill(target, sig)
        except ProcessLookupError:
            pass

    try:
        send(pid, signal.SIGSTOP)
        for _ in range(8):
            result = subprocess.run(['/bin/ps', '-A', '-o', 'pid=,ppid='],
                                    capture_output=True, text=True, check=True, timeout=10)
            pairs = [tuple(map(int, row.split())) for row in result.stdout.splitlines()
                     if len(row.split()) == 2]
            descendants = {pid}
            while True:
                children = {child for child, parent in pairs if parent in descendants}
                if children <= descendants:
                    break
                descendants.update(children)
            pending = descendants - stopped
            if not pending:
                break
            for child in pending:
                send(child, signal.SIGSTOP)
                stopped.add(child)
        else:
            raise OSError('Cannot freeze converter process tree')
    finally:
        for child in stopped - {pid}:
            send(child, signal.SIGKILL)
        send(pid, signal.SIGKILL)


def _watch_parent(parent_pid, stopped):
    """POSIX equivalent of a kill-on-close job when the GUI crashes."""
    while not stopped.wait(.5):
        if os.getppid() != parent_pid:
            os.killpg(os.getpid(), signal.SIGKILL)
            return


def isolated_worker_main(inbox, outbox, config, parent_pid=None):
    # A group named exactly after our spawned child PID is safe for the parent
    # to kill. Never signal getpgid(pid), which could still be the GUI's group
    # during early startup. Direct worker_main callers remain test-friendly.
    if os.name != 'nt':
        try:
            os.setsid()
            os.umask(0o077)
        except OSError:
            outbox.put({'event': 'fatal', 'message': '无法隔离本地处理进程，未开始处理文件。'})
            return
    stopped = threading.Event()
    if os.name != 'nt' and parent_pid is not None:
        threading.Thread(target=_watch_parent, args=(parent_pid, stopped), daemon=True).start()
    try:
        worker_main(inbox, outbox, config)
    finally:
        stopped.set()


def worker_main(inbox, outbox, config: dict, engine_factory=None):
    if engine_factory is None:
        from .engine import Engine
        engine_factory = Engine
    engine = None
    warmup = None
    try:
        engine = engine_factory(**{k: Path(v) for k, v in config.items() if v})
        ready = {'event': 'ready'}
        if hasattr(engine, 'resource_snapshot'):
            last_resources = ready['resources'] = engine.resource_snapshot()
            warmup = threading.Thread(target=engine.status, name='resource-warmup')
            warmup.start()
        outbox.put(ready)
        while True:
            # Only this thread sends state. A late command snapshot must never
            # overwrite a completed background check with an older pending state.
            if warmup is not None:
                checking = warmup.is_alive()
                resources = engine.resource_snapshot()
                if not checking or resources != last_resources:
                    outbox.put({'event': 'resources', 'resources': resources, 'checking': checking})
                    last_resources = resources
                if not checking:
                    warmup.join()
                    warmup = None
            try:
                request = inbox.get(timeout=.1 if warmup is not None else None)
            except queue.Empty:
                continue
            if request is None:
                break
            ident, method = request.get('id'), request.get('method')
            try:
                if method not in METHODS:
                    raise ValueError('Unsupported local command')
                kwargs=dict(request.get('kwargs', {}))
                if method=='enhance':
                    def progress(done,total):
                        outbox.put({'event':'progress','id':ident,'method':'enhance','done':done,'total':total,
                                    'message':f'本机增强识别 {done}/{total}'})
                    kwargs['progress']=progress
                value = getattr(engine, method)(*request.get('args', []), **kwargs)
                try:
                    state = engine.snapshot() if method not in {'close', 'list_projects'} else {}
                except Exception:
                    state = {}
                outbox.put({'event': 'result', 'id': ident, 'method': method,
                            'ok': True, 'value': value, 'snapshot': state})
            except Exception as exc:
                # Do not return traceback/str(exception): third-party errors may contain document data.
                code = getattr(exc, 'code', 'operation_failed')
                message = getattr(exc, 'message', '处理未完成，请检查文件或资源配置后重试。')
                try:
                    state = engine.snapshot() if method != 'list_projects' else {}
                except Exception:
                    state = {'project': None, 'documents': [], 'entities': []}
                outbox.put({'event': 'result', 'id': ident, 'method': method,
                            'ok': False, 'code': code, 'message': message, 'snapshot': state})
    except Exception:
        outbox.put({'event': 'fatal', 'message': '本地处理进程无法启动，请检查离线资源包是否完整。'})
    finally:
        if warmup is not None:
            engine.runtime.stop_checks()
            warmup.join()
        if engine is not None:
            try:
                engine.close()
            except Exception:
                pass


class ProcessBridge:
    """Owned by the GUI thread; every expensive operation stays in a spawned process."""
    def __init__(self, **config):
        self.config = {k: str(v) for k, v in config.items() if v is not None}
        self.process = None
        self.job = None
        self.inbox = self.outbox = None
        self.start()

    def start(self):
        context = mp.get_context('spawn')
        self.inbox, self.outbox = context.Queue(), context.Queue()
        self.process = context.Process(target=isolated_worker_main,
                                       args=(self.inbox, self.outbox, self.config, os.getpid()), daemon=False)
        self.process.start()
        try:
            self.job = WindowsJob(self.process.pid) if os.name == 'nt' else None
        except OSError:
            # Some managed hosts prohibit nested jobs; explicit cancellation still kills the tree.
            self.job = None

    def send(self, method: str, args=None, kwargs=None) -> str:
        if method not in METHODS:
            raise ValueError('Unsupported local command')
        ident = uuid.uuid4().hex
        self.inbox.put({'id': ident, 'method': method, 'args': args or [], 'kwargs': kwargs or {}})
        return ident

    def receive(self) -> list[dict]:
        result = []
        while True:
            try:
                result.append(self.outbox.get_nowait())
            except queue.Empty:
                return result

    def alive(self) -> bool:
        return self.process is not None and self.process.is_alive()

    def stop(self, graceful=False):
        if self.process is not None:
            if graceful:
                self.inbox.put(None)
                self.process.join(timeout=1.5)
            if os.name != 'nt':
                # Includes LibreOffice descendants, even if the worker itself
                # has already exited. A not-yet-started session has no group.
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.process.join(timeout=2)
            if self.process.is_alive():
                if self.job is not None:
                    self.job.close()
                    self.process.join(timeout=2)
                elif os.name == 'nt':
                    # LibreOffice is a child of this worker; cancellation must stop it too.
                    try:
                        subprocess.run(['taskkill', '/PID', str(self.process.pid), '/T', '/F'],
                                       capture_output=True, creationflags=0x08000000, timeout=10)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                if self.process.is_alive():
                    self.process.terminate()
                self.process.join(timeout=3)
            if self.process.is_alive():
                self.process.kill()
                self.process.join(timeout=2)
            self.process.close()
            self.process = None
        if self.job is not None:
            self.job.close()
            self.job = None
        for q in (self.inbox, self.outbox):
            if q is not None:
                q.cancel_join_thread()
                q.close()

    def restart(self):
        self.stop()
        self.start()
