"""Isolated test of one tool.

A tool is only promoted after it ran here: its own process, a scratch
directory, a scrubbed environment, the network blocked, a known input and a
known expected output. Any difference between what it produced and what was
expected refuses promotion.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

RUNNER = r'''
import importlib.util
import json
import sys
import traceback


def _block_network():
    import socket

    def _blocked(*args, **kwargs):
        raise OSError("ARM sandbox: network access is blocked")

    for name in ("socket", "create_connection", "socketpair", "getaddrinfo", "gethostbyname"):
        if hasattr(socket, name):
            setattr(socket, name, _blocked)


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
        isolation = "process,scrubbed-env,socket-block"
        if _netns_available():
            command = ["unshare", "-n", "--"] + command
            isolation = "netns,process,scrubbed-env,socket-block"

        try:
            completed = subprocess.run(command, cwd=workdir, env=env, capture_output=True,
                                       text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return TestResult(False, f"timeout after {timeout}s", isolation, exit_code=None)

        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        if completed.returncode != 0:
            if completed.returncode == 3 or "NETWORK_BLOCKED" in stderr:
                reason = "tool tried to open a network connection; blocked in the sandbox"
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
    isolation = "process,scrubbed-env,socket-block"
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
