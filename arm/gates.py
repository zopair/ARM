"""Promotion gates: ruff, bandit, then the isolated test.

A built tool is promoted only when all three pass, in this order:

1. ``ruff check`` and ``ruff format --check``: lint and formatting
2. ``bandit``: security findings (exec, subprocess, shell, hard-coded secrets,
   file writes)
3. the isolated test in :mod:`arm.sandbox`: one process, scrubbed environment,
   network blocked, output compared byte for byte

The gates run in the order above and every one of them runs, so a repair has the
whole picture. A tool that fails any gate is never promoted: a partial pass is a
failure, and the model saying the code is fine is not a gate result. When a gate
tool is not installed the gate fails closed with that reason instead of passing.

Lint reads a copy of the tool written 0644 in a scratch directory. ARM writes
tools as data, never as executables, so the file's own mode is not part of what
is being judged; that also keeps the gate honest on a filesystem that ignores
chmod.

The gate tools are development dependencies, installed at run time
(``pip install -r requirements-dev.txt``). They are never imported, only run, so
the fixture-based tests stay offline.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from arm import sandbox

NOT_INSTALLED = "not installed"
PASSED = "passed"
FAILED = "failed"
NOT_RUN = "not run"

REQUIRED_GATES = ("ruff", "bandit", "test")
GATE_TIMEOUT = 60
OUTPUT_LIMIT = 2500


@dataclass
class Gate:
    name: str
    passed: bool
    output: str = ""
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "gate": self.name,
            "passed": self.passed,
            "detail": self.detail,
            "output": self.output[:OUTPUT_LIMIT],
        }


def _resolve(tool: str) -> list:
    found = shutil.which(tool)
    if found:
        return [found]
    return [sys.executable, "-m", tool]


def _gate_env(cache: str) -> dict:
    """The environment a gate tool runs in: its own cache, nothing else changed.

    HOME is kept: a gate tool installed with ``pip install --user`` lives under it
    and would be invisible otherwise. Only the caches move into the scratch dir,
    so a gate never writes into the repository.
    """
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "TMPDIR": cache,
        "RUFF_CACHE_DIR": str(Path(cache) / "ruff"),
    }
    home = os.environ.get("HOME")
    if home:
        env["HOME"] = home
    return env


def _run(command, cache, timeout=GATE_TIMEOUT):
    try:
        completed = subprocess.run(command, capture_output=True, text=True,
                                   timeout=timeout, env=_gate_env(cache))
    except OSError as exc:
        return 127, f"{command[0]} is not installed; the promotion gate needs it ({exc})"
    except subprocess.TimeoutExpired:
        return 124, f"{' '.join(command[:3])} timed out after {timeout}s"
    output = (completed.stdout or "") + (completed.stderr or "")
    if completed.returncode != 0 and "No module named" in output:
        return 127, f"{command[0]} is not installed; the promotion gate needs it ({output.strip()})"
    return completed.returncode, output


def _missing_tool(tool_path, name: str) -> "Gate | None":
    """A gate on a file that is not there is a failed gate, never an exception.

    Callers batch gates, sometimes in parallel: an exception here cancels the batch
    and leaves the run with no verdict at all. Worse, a gate that returns success for
    a path it never read is a gate that passed nothing.
    """
    path = Path(tool_path)
    if not path.is_file():
        return Gate(name, False, "", f"tool file does not exist: {path.name}")
    return None


def _readable_copy(tool_path, cache) -> Path:
    copy = Path(cache) / Path(tool_path).name
    copy.write_bytes(Path(tool_path).read_bytes())
    copy.chmod(0o644)
    return copy


def ruff_gate(tool_path) -> Gate:
    missing = _missing_tool(tool_path, "ruff")
    if missing is not None:
        return missing
    with tempfile.TemporaryDirectory(prefix="arm-ruff-") as cache:
        copy = _readable_copy(tool_path, cache)
        checks = ((["check", "--no-cache", str(copy)], "ruff check"),
                  (["format", "--check", str(copy)], "ruff format --check"))
        for args, label in checks:
            code, output = _run(_resolve("ruff") + args, cache)
            if code != 0:
                return Gate("ruff", False, output.replace(str(copy), Path(tool_path).name), label)
    return Gate("ruff", True, "", "ruff check and ruff format --check")


def bandit_gate(tool_path) -> Gate:
    missing = _missing_tool(tool_path, "bandit")
    if missing is not None:
        return missing
    with tempfile.TemporaryDirectory(prefix="arm-bandit-") as cache:
        code, output = _run(_resolve("bandit") + ["-q", "-f", "txt", str(tool_path)], cache)
    if code != 0:
        return Gate("bandit", False, output, "bandit -q -f txt")
    return Gate("bandit", True, "", "bandit -q -f txt")


def code_gates(path) -> dict:
    """Ruff and bandit as recorded status strings, for the attempt record.

    This is the recording view: it never decides anything. Enforcement is
    :func:`run_gates`, which refuses promotion unless every gate passed.
    """
    if path is None or not Path(path).exists():
        return {"ruff": NOT_RUN, "bandit": NOT_RUN}
    out = {}
    for name, gate in (("ruff", ruff_gate), ("bandit", bandit_gate)):
        result = gate(path)
        if result.passed:
            out[name] = PASSED
        elif NOT_INSTALLED in result.output:
            out[name] = NOT_INSTALLED
        else:
            out[name] = FAILED
    return out


def test_gate(*, tool_path, entry, params, input_text, expected_text, timeout=20, exact=True,
              chunks=None):
    if chunks:
        result = sandbox.run_isolated_chunks(tool_path=tool_path, entry=entry, params=params,
                                             chunks=chunks, expected_text=expected_text,
                                             timeout=timeout, expect_exact=exact)
    else:
        result = sandbox.run_isolated(tool_path=tool_path, entry=entry, params=params,
                                      input_text=input_text, expected_text=expected_text,
                                      timeout=timeout, expect_exact=exact)
    detail = result.isolation if result.passed else result.reason
    output = "" if result.passed else (result.stderr or result.reason)
    return Gate("test", result.passed, output, detail), result


def run_gates(*, tool_path, entry, params, input_text, expected_text, timeout=20,
              tools=None, exact=True, chunks=None) -> dict:
    """Run every gate in order. A single failure is a failed promotion.

    ``exact=False`` turns the isolated test into a smoke gate: the tool has to
    run and return output, without the byte-for-byte comparison. Only a reduced
    tool is gated that way, and its result is labelled below what was asked.
    """
    tools = dict(tools or {})
    results = []
    test_result = None
    for name in REQUIRED_GATES:
        if name == "ruff":
            results.append(tools.get("ruff", ruff_gate)(tool_path))
        elif name == "bandit":
            results.append(tools.get("bandit", bandit_gate)(tool_path))
        else:
            gate, test_result = test_gate(tool_path=tool_path, entry=entry, params=params,
                                          input_text=input_text, expected_text=expected_text,
                                          timeout=timeout, exact=exact, chunks=chunks)
            results.append(gate)
    failed = [gate.name for gate in results if not gate.passed]
    output = "\n".join(
        f"== {gate.name} ({gate.detail}) ==\n{gate.output.strip()}"
        for gate in results if not gate.passed and gate.output.strip()
    )
    return {
        "passed": not failed,
        "failed": failed,
        "gates": [gate.to_dict() for gate in results],
        "output": output[:OUTPUT_LIMIT * 2],
        "test": test_result,
    }
