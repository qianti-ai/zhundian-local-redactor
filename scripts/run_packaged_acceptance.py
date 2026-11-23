"""Launch the frozen offline diagnostic with a restricted environment.

Connection-table sampling is an observation aid, not packet capture or proof
that no networking occurred. Only the launched process tree is recorded/killed.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time

import psutil
from release_integrity import runtime_digest

ROOT = Path(__file__).resolve().parents[1]
INTERVAL = 0.1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path, default=ROOT / "dist" / "ZhundianRedactor" / "ZhundianRedactor.exe")
    parser.add_argument("--destination", type=Path, default=ROOT / "artifacts" / "packaged-selftest")
    parser.add_argument("--report", type=Path, default=ROOT / "artifacts" / "packaged-launch-report.json")
    args = parser.parse_args()
    executable = args.executable.resolve()
    destination = args.destination.resolve()
    if os.name != "nt":
        raise SystemExit("This acceptance launcher requires Windows.")
    if not executable.is_file():
        raise SystemExit("The packaged executable is not present yet.")
    bundle_hash = runtime_digest(executable.parent)
    if destination.exists():
        raise SystemExit("The diagnostic destination must be new; existing results are never removed or reused.")
    longest_preview = (destination / "local" / "temporary" / "session-12345678" /
                       ("d" * 32) / ("candidate-" + "c" * 32) / "check" / "preview" / ("f" * 32 + ".pdf"))
    if len(str(longest_preview)) >= 260:
        raise SystemExit("Choose a shorter --destination (for example artifacts/pkg-ok); nested diagnostic preview paths would exceed Windows MAX_PATH.")
    destination.mkdir(parents=True, exist_ok=False)
    windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    removed = {"pythonpath", "pythonhome", "zd_redactor_resources"}
    environment = {k: v for k, v in os.environ.items() if k.lower() not in removed}
    environment["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))
    environment["PYTHONNOUSERSITE"] = "1"
    report = {
        "schema": 1, "started_utc": datetime.now(timezone.utc).isoformat(),
        "synthetic_only": True, "executable": str(executable),
        "executable_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
        "runtime_bundle_sha256": bundle_hash,
        "destination": str(destination), "status": "running", "passed": False,
        "environment": {"path": environment["PATH"], "removed_variables": sorted(removed),
                        "working_directory_outside_source": True, "hidden_window": True},
        "timeout_seconds": 240,
        "network_observation": {
            "method": "psutil inet connection-table sampling, filtered to owned process identities",
            "requested_interval_seconds": INTERVAL, "samples": 0,
            "maximum_observed_sample_interval_seconds": 0,
            "packet_capture": False, "network_disabled": False,
            "limitations": "Polling may miss short-lived connections and unconnected UDP/DNS traffic. No observed remote address is not proof of no network activity. This is not clean-machine or disconnected-network validation.",
            "remote_addresses": [], "connections": [], "errors": [],
        },
        "processes": [], "exit_code": None, "timed_out": False,
    }
    owned = {}
    connections = {}
    errors = set()
    process = None
    started = time.monotonic()
    previous_sample = None

    def save():
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    def add(member):
        try:
            identity = (member.pid, member.create_time())
            if identity not in owned:
                owned[identity] = member
                report["processes"].append({"pid": member.pid, "created_at": identity[1], "name": member.name()})
        except psutil.NoSuchProcess:
            pass
        except psutil.Error as exc:
            errors.add(("identify_process", type(exc).__name__, member.pid))

    def sample():
        nonlocal previous_sample
        now = time.monotonic()
        if previous_sample is not None:
            delta = now - previous_sample
            report["network_observation"]["maximum_observed_sample_interval_seconds"] = max(
                report["network_observation"]["maximum_observed_sample_interval_seconds"], round(delta, 4))
        previous_sample = now
        active_pids = set()
        for identity, member in list(owned.items()):
            try:
                if not member.is_running() or member.create_time() != identity[1]:
                    continue
                active_pids.add(member.pid)
                for child in member.children(recursive=True):
                    add(child)
                    active_pids.add(child.pid)
            except psutil.NoSuchProcess:
                continue
            except psutil.Error as exc:
                errors.add(("enumerate_tree", type(exc).__name__, member.pid))
        try:
            # One OS table read per sample. Never retain other applications' rows.
            rows = psutil.net_connections(kind="inet")
            for connection in rows:
                if connection.pid not in active_pids or not connection.raddr:
                    continue
                remote = (connection.raddr.ip, connection.raddr.port)
                local = (connection.laddr.ip, connection.laddr.port) if connection.laddr else ("", 0)
                key = (connection.pid, int(connection.family), int(connection.type), *local, *remote, connection.status)
                elapsed = round(now - started, 3)
                record = connections.setdefault(key, {
                    "pid": connection.pid, "family": socket.AddressFamily(connection.family).name,
                    "transport": socket.SocketKind(connection.type).name,
                    "local_address": list(local), "remote_address": list(remote), "status": connection.status,
                    "first_seen_seconds": elapsed, "last_seen_seconds": elapsed, "samples": 0,
                })
                record["last_seen_seconds"] = elapsed
                record["samples"] += 1
        except psutil.Error as exc:
            errors.add(("inet_connection_table", type(exc).__name__, None))
        report["network_observation"]["samples"] += 1

    def kill_owned_tree():
        # Capture descendants before parents terminate, then retain create-time
        # checks so PID reuse can never cause an unrelated process to be killed.
        sample()
        members = []
        for identity, member in reversed(list(owned.items())):
            try:
                if member.is_running() and member.create_time() == identity[1]:
                    member.kill()
                    members.append(member)
            except psutil.NoSuchProcess:
                pass
            except psutil.Error as exc:
                errors.add(("terminate_owned_process", type(exc).__name__, member.pid))
        _, remaining = psutil.wait_procs(members, timeout=5)
        report["remaining_owned_pids"] = [member.pid for member in remaining]

    save()
    try:
        with tempfile.TemporaryDirectory(prefix="zd-packaged-launch-") as temporary_cwd:
            assert not Path(temporary_cwd).resolve().is_relative_to(ROOT)
            # The frozen self-test requires an entirely empty destination. Keep
            # launcher logs beside its report, outside the synthetic workspace.
            stdout_path = args.report.with_suffix(".stdout.log")
            stderr_path = args.report.with_suffix(".stderr.log")
            report["launcher_logs"] = {"stdout": str(stdout_path.resolve()), "stderr": str(stderr_path.resolve())}
            with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
                startup = subprocess.STARTUPINFO()
                startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startup.wShowWindow = subprocess.SW_HIDE
                process = subprocess.Popen(
                    [str(executable), "--self-test", str(destination)], cwd=temporary_cwd,
                    env=environment, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                    creationflags=subprocess.CREATE_NO_WINDOW, startupinfo=startup,
                )
                add(psutil.Process(process.pid))
                report["root_pid"] = process.pid
                while True:
                    turn = time.monotonic()
                    sample()
                    code = process.poll()
                    if code is not None:
                        report["exit_code"] = code
                        break
                    if turn - started >= 240:
                        report["timed_out"] = True
                        kill_owned_tree()
                        report["exit_code"] = process.wait(timeout=5)
                        break
                    time.sleep(max(0, INTERVAL - (time.monotonic() - turn)))
                # A correctly completed packaged run should leave no live workers.
                lingering = [m.pid for identity, m in owned.items() if m.is_running() and m.create_time() == identity[1]]
                report["lingering_owned_pids_at_exit"] = lingering
                if lingering:
                    kill_owned_tree()
                selftest_path = destination / "packaged-selftest.json"
                if selftest_path.is_file():
                    report["selftest"] = json.loads(selftest_path.read_text(encoding="utf-8"))
                report["passed"] = bool(report["exit_code"] == 0 and not report["timed_out"]
                                        and not lingering and report.get("selftest", {}).get("passed")
                                        and report.get("selftest", {}).get("frozen"))
                report["status"] = "passed" if report["passed"] else "failed"
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = {"type": type(exc).__name__, "message": str(exc)}
        if process is not None:
            kill_owned_tree()
    finally:
        try:
            report['runtime_unchanged'] = runtime_digest(executable.parent) == bundle_hash
        except Exception:
            report['runtime_unchanged'] = False
        if not report['runtime_unchanged']:
            report['passed'] = False
            report['status'] = 'failed'
        report["network_observation"]["connections"] = list(connections.values())
        report["network_observation"]["remote_addresses"] = sorted({f"{r['remote_address'][0]}:{r['remote_address'][1]}" for r in connections.values()})
        report["network_observation"]["errors"] = [{"operation": a, "type": b, "pid": c} for a, b, c in sorted(errors, key=str)]
        report["network_observation"]["observed_remote_connection"] = bool(connections)
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        report["finished_utc"] = datetime.now(timezone.utc).isoformat()
        save()
    print(json.dumps({"status": report["status"], "seconds": report["elapsed_seconds"],
                      "remote_addresses_observed": len(report["network_observation"]["remote_addresses"]),
                      "report": str(args.report.resolve())}, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
