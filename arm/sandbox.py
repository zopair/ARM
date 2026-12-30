"""Isolated test of one tool.

A tool is only promoted after it ran here: its own process, a scratch
directory, a scrubbed environment, the network blocked, a known input and a
known expected output. Any difference between what it produced and what was
expected refuses promotion.

The run is confined by an audit hook installed before the tool is loaded: it
may read and write only inside its own scratch directory (plus the Python
installation it is running on), it may not start a process, load ``ctypes`` or
open a socket. The expected output is never written into the scratch
directory, so a tool that tries to read the task's ``*.expected.*`` fixture
from disk is refused instead of passing on a copied answer.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

BLOCKED_MARKER = "ARM sandbox: blocked"

RUNNER = r'''
import importlib.util
import json
import os
import sys
import traceback

BLOCKED = "ARM sandbox: blocked"
SCRATCH = os.path.realpath(os.getcwd())

#: read-only paths a tool may still touch: its own Python installation, and the
#: few system files a standard-library call reads without being asked (the
#: timezone database, the null and random devices, its own process entry).
_READ_ROOTS = tuple(sorted({
    SCRATCH,
    os.path.realpath(sys.base_prefix),
    os.path.realpath(sys.prefix),
    *[os.path.realpath(entry) for entry in sys.path if entry],
    "/etc/localtime",
    "/etc/timezone",
    "/usr/share/zoneinfo",
    "/dev/null",
    "/dev/urandom",
    "/proc/self",
}))


def _inside(path, roots):
    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        return False
    return any(real == root or real.startswith(root + os.sep) for root in roots)


def _deny(detail):
    sys.stderr.write(BLOCKED + " " + detail + "\n")
    sys.stderr.flush()
    sys.exit(5)


def _audit(event, args):
    if event in {"subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn",
                 "os.fork", "os.forkpty", "pty.spawn", "os.startfile"}:
        _deny("starting a process is blocked")
    if event in {"ctypes.dlopen", "ctypes.dlsym", "ctypes.dlsym/handle", "ctypes.call_function",
                 "ctypes.set_exception"}:
        _deny("ctypes is blocked")
    if event == "import" and args and isinstance(args[0], str):
        name = args[0]
        if name == "ctypes" or name.startswith("ctypes."):
            _deny("ctypes is blocked")
        if name in {"subprocess", "_posixsubprocess"}:
            _deny("starting a process is blocked")
    if event in {"socket.__new__", "socket.connect", "socket.bind", "socket.getaddrinfo",
                 "socket.gethostbyname", "socket.sendto"}:
        _deny("network access is blocked")
    if event == "open":
        path = args[0] if args else None
        if path is None or isinstance(path, int):
            return
        mode = args[1] if len(args) > 1 else ""
        flags = args[2] if len(args) > 2 else 0
        writing = isinstance(mode, str) and any(char in mode for char in "wax+")
        if not writing and isinstance(flags, int):
            writing = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND))
        if writing:
            if not _inside(path, (SCRATCH,)):
                _deny("writing outside the scratch directory is blocked")
        elif not _inside(path, _READ_ROOTS):
            _deny("reading outside the scratch directory is blocked")
    elif event in {"os.listdir", "os.scandir"}:
        path = args[0] if args else "."
        if isinstance(path, int):
            return
        if not _inside(path or ".", _READ_ROOTS):
            _deny("listing outside the scratch directory is blocked")
    elif event in {"os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.chmod", "os.symlink",
                   "os.link", "os.truncate", "os.utime"}:
        for target in args:
            if isinstance(target, (str, bytes)) and not _inside(target, (SCRATCH,)):
                _deny("changing files outside the scratch directory is blocked")


def _block_network():
    import socket

    def _blocked(*args, **kwargs):
        raise OSError("ARM sandbox: network access is blocked")

    for name in ("socket", "create_connection", "socketpair", "getaddrinfo", "gethostbyname"):
        if hasattr(socket, name):
            setattr(socket, name, _blocked)


sys.addaudithook(_audit)
_block_network()

tool_path, entry, params_json, input_path, output_path = sys.argv[1:6]
spec = importlib.util.spec_from_file_location("arm_tool_under_test", tool_path)
module = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(module)
except Exception:
    traceback.print_exc()
    sys.exit(2)

fn = getattr(module, entry, None)
if not callable(fn):
    print("entry point %r is missing or not callable" % entry, file=sys.stderr)
    sys.exit(2)

text = open(input_path, encoding="utf-8").read()
try:
    result = fn(text, json.loads(params_json))
except OSError as exc:
    if "network access is blocked" in str(exc):
        print("NETWORK_BLOCKED", file=sys.stderr)
        sys.exit(3)
    traceback.print_exc()
    sys.exit(2)
except Exception:
    traceback.print_exc()
    sys.exit(2)

if isinstance(result, str):
    result = {"output": result}
if not isinstance(result, dict) or not isinstance(result.get("output"), str):
    print("entry point must return a string or a dict with a string 'output'", file=sys.stderr)
    sys.exit(4)

open(output_path, "w", encoding="utf-8").write(result["output"])
meta = {key: value for key, value in result.items() if key != "output"}
print(json.dumps({"ok": True, "meta": meta}))
'''

BASE_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "PYTHONIOENCODING": "utf-8",
}


@dataclass
class TestResult:
    passed: bool
    reason: str
    isolation: str
    exit_code: int | None = None
    actual: str = ""
    expected: str = ""
    stdout: str = ""
    stderr: str = ""
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "reason": self.reason,
            "isolation": self.isolation,
            "exit_code": self.exit_code,
        }


_netns_cache = {}


def _netns_available() -> bool:
    if "value" in _netns_cache:
        return _netns_cache["value"]
    unshare = shutil.which("unshare")
    available = False
    if unshare:
        try:
            probe = subprocess.run([unshare, "-n", "--", "true"], capture_output=True, timeout=10)
            available = probe.returncode == 0
        except (OSError, subprocess.SubprocessError):
            available = False
    _netns_cache["value"] = available
    return available


def run_isolated(*, tool_path, entry, params, input_text, expected_text, timeout=20,
                 expect_exact=True) -> TestResult:
    """Run one tool in isolation.

    With ``expect_exact`` (the default) the output must equal the expected
    output byte for byte. Without it the tool only has to run and return the
    right shape, which is the smoke gate a reduced tool faces.
    """
    tool_path = Path(tool_path)
    if not tool_path.exists():
        return TestResult(False, f"tool file not found: {tool_path}", "none")

    workdir = Path(tempfile.mkdtemp(prefix="arm-sandbox-"))
    try:
        (workdir / "runner.py").write_text(RUNNER, encoding="utf-8")
        (workdir / "tool.py").write_text(tool_path.read_text(encoding="utf-8"), encoding="utf-8")
        (workdir / "input.txt").write_text(input_text, encoding="utf-8")

        env = dict(BASE_ENV)
        env["HOME"] = str(workdir)
        env["TMPDIR"] = str(workdir)

        command = [sys.executable, "-I", "runner.py", "tool.py", entry,
                   json.dumps(params or {}), "input.txt", "out.txt"]
        isolation = "process,scrubbed-env,socket-block,fs-confine,no-process"
        if _netns_available():
            command = ["unshare", "-n", "--"] + command
            isolation = "netns,process,scrubbed-env,socket-block,fs-confine,no-process"

        try:
            completed = subprocess.run(command, cwd=workdir, env=env, capture_output=True,
                                       text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return TestResult(False, f"timeout after {timeout}s", isolation, exit_code=None)

        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        if completed.returncode != 0:
            if (completed.returncode == 3 or "NETWORK_BLOCKED" in stderr
                    or "network access is blocked" in stderr):
                reason = "tool tried to open a network connection; blocked in the sandbox"
            elif completed.returncode == 5 or BLOCKED_MARKER in stderr:
                reason = ("tool tried to read or write outside its scratch directory, or start a "
                          "process; blocked in the sandbox")
            elif completed.returncode == 4:
                reason = "tool returned the wrong shape"
            else:
                reason = f"tool failed with exit code {completed.returncode}"
            return TestResult(False, reason, isolation, completed.returncode, "", expected_text, stdout, stderr)

        out_path = workdir / "out.txt"
        actual = out_path.read_text(encoding="utf-8") if out_path.exists() else ""
        meta = {}
        if stdout.strip():
            try:
                meta = json.loads(stdout.strip().splitlines()[-1]).get("meta", {})
            except (json.JSONDecodeError, AttributeError):
                meta = {}
        if not expect_exact:
            return TestResult(True, "the tool ran and returned output", isolation,
                              completed.returncode, actual, expected_text, stdout, stderr, meta)
        if actual != expected_text:
            return TestResult(False, "output does not match the expected output", isolation,
                              completed.returncode, actual, expected_text, stdout, stderr)
        return TestResult(True, "output matches the expected output", isolation,
                          completed.returncode, actual, expected_text, stdout, stderr, meta)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def run_isolated_chunks(*, tool_path, entry, params, chunks, expected_text, timeout=20,
                        expect_exact=True) -> TestResult:
    """Run the same tool on every piece of the input and join the outputs in order.

    This is the split route: a smaller piece is easier to get right, and the
    joined output is still compared byte for byte with the whole expected output.
    """
    isolation = "process,scrubbed-env,socket-block,fs-confine,no-process"
    produced = []
    for position, chunk in enumerate(chunks, start=1):
        result = run_isolated(tool_path=tool_path, entry=entry, params=params, input_text=chunk,
                              expected_text="", timeout=timeout, expect_exact=False)
        isolation = result.isolation
        if not result.passed:
            return TestResult(False, f"piece {position} of {len(chunks)} failed: {result.reason}",
                              isolation, result.exit_code, "", expected_text,
                              result.stdout, result.stderr)
        produced.append(result.actual)
    joined = "".join(produced)
    if not expect_exact:
        return TestResult(True, "the tool ran on every piece", isolation, 0, joined, expected_text)
    if joined != expected_text:
        return TestResult(False, "output does not match the expected output", isolation, 0,
                          joined, expected_text)
    return TestResult(True, "output matches the expected output", isolation, 0, joined, expected_text)


def environment_keys() -> list:
    """The only environment variables a tool ever sees inside the sandbox."""
    return sorted(set(BASE_ENV) | {"HOME", "TMPDIR"})
