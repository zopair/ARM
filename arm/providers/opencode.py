"""OpenCode provider: OpenCode writes the tool, ARM judges it.

OpenCode (https://github.com/anomalyco/opencode, MIT) is the code-writing layer.
ARM keeps everything that decides the outcome: the task plan, the acceptance
criterion, the library index, the promotion gates and the promotion itself.

One call is one non-interactive ``opencode run`` in a throwaway directory:

* ``--standalone`` so no shared background service is involved
* ``--auto`` so a permission the config does not deny cannot block a scripted run
* ``--archived`` so scripted sessions stay out of the session lists
* ``-m <provider>/<model>`` from ``ARM_OPENCODE_MODEL`` (default one of
  OpenCode's free models, which needs no account and no key)

The directory holds a config that denies ``bash``, ``webfetch`` and writes
outside the directory, and allows editing only inside it. The model is asked for
exactly one file, ``tool.py``. ARM reads it, and the same validation as the
gemini provider applies: the source must parse with ``ast`` and define a
top-level ``run(text, params)``. Anything else is a failed build.

The environment is minimal, not the operator's: OpenCode gets ``PATH``, ``HOME``
(so it finds its own configuration and credentials), a locale, ``TMPDIR`` and a
dumb terminal, and nothing else. A key exported in the caller's shell is not
passed through unless its name is listed in ``ARM_OPENCODE_PASSTHROUGH_ENV``.
No key is written by ARM into the directory, a log line or a report.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from arm.providers.base import PLAN_STEPS, BuildResult, Provider, ProviderError
from arm.providers.toolcode import slug, task_brief, validate_tool

DEFAULT_MODEL = "opencode/deepseek-v4.1-flash-free"
DEFAULT_STRONG_MODEL = "opencode/big-pickle"
DEFAULT_MAX_CALLS = 6
DEFAULT_TIMEOUT = 240
TOOL_FILE = "tool.py"
#: Opt-in: names of extra environment variables OpenCode may see, comma separated.
PASSTHROUGH_ENV = "ARM_OPENCODE_PASSTHROUGH_ENV"

#: what OpenCode may do inside the throwaway directory, and nothing else
CONFIG = {
    "$schema": "https://opencode.ai/config.json",
    "permission": {
        "bash": "deny",
        "webfetch": "deny",
        "external_directory": "deny",
        "edit": "allow",
    },
}


def workspace_env(home=None) -> dict:
    """The environment OpenCode runs in: what it needs, and no secret by accident.

    A coding agent that can write files does not need the operator's whole
    environment. ``HOME`` is kept so OpenCode finds its own configuration and
    stored credentials; anything else must be named in
    ``ARM_OPENCODE_PASSTHROUGH_ENV`` to be passed on.
    """
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "TERM": "dumb",
        "NO_COLOR": "1",
    }
    chosen = home or os.environ.get("HOME")
    if chosen:
        env["HOME"] = chosen
    for name in (os.environ.get(PASSTHROUGH_ENV) or "").split(","):
        name = name.strip()
        if name and name in os.environ:
            env[name] = os.environ[name]
    return env


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def build_prompt(need: dict, acceptance: dict | None = None) -> str:
    header = "\n".join([
        "You write one small Python tool for ARM, a harness that fills a gap in its own tool library.",
        "",
        f"Write exactly one file in this directory, named {TOOL_FILE}, holding the tool.",
        "Do not create, modify or delete anything else. Do not run commands.",
        "",
    ])
    return header + task_brief(need, acceptance)


def build_repair_prompt(need: dict, acceptance: dict | None, code: str, failure: str) -> str:
    return (
        "You wrote one small Python tool for ARM and it failed the promotion gates. "
        f"Rewrite {TOOL_FILE} so every gate passes.\n\n"
        "The exact output of the gates that failed:\n"
        f"{_truncate(failure, 2500)}\n\n"
        f"The tool you wrote:\n```python\n{_truncate(code, 4000)}\n```\n\n"
        "The rules are unchanged.\n\n"
        + build_prompt(need, acceptance)
    )


def build_different_prompt(need: dict, acceptance: dict | None, previous: str) -> str:
    """A fresh build that must not repeat the approach that already failed."""
    return (
        "An earlier route at this gap failed. Build the tool a different way.\n\n"
        f"What failed: {_truncate(previous, 1500)}\n\n"
        "Do not reuse that approach, that structure or that code. Pick a materially different\n"
        "method for the same goal.\n\n"
        + build_prompt(need, acceptance)
    )


def build_reduced_prompt(need: dict, acceptance: dict | None, failure: str) -> str:
    capability = need.get("capability") or "an unnamed gap"
    params = json.dumps(need.get("params") or {}, ensure_ascii=False)
    return "\n".join([
        "The full tool for this gap could not be built and gated. Build the smallest useful",
        f"piece of it instead: write {TOOL_FILE} and nothing else.",
        "",
        "Keep the core of the job and drop the edge cases, the options and the extras. Do less",
        "rather than fail: it must run on the real input without raising. In the module docstring,",
        "state in one line what it does and what it does not cover.",
        "",
        f"Gap: {capability}",
        f"params that will be passed to run: {params}",
        "",
        "Why the full attempts failed:",
        _truncate(failure, 2000),
        "",
        "The rules are unchanged:",
        "- one Python 3.10 file, standard library only",
        "- no network call, no file write, no subprocess, no exec, no environment variable",
        '- define def run(text, params) and return a dict with a string key "output"',
        "- formatted the way `ruff format` writes it, with no lint errors and nothing bandit reports",
    ])


def _truncate(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:limit] + "\n... (truncated)"


def _tail(text: str, limit: int = 600) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else "..." + text[-limit:]


def run_opencode(*, binary, model, prompt, timeout):
    """One non-interactive run in a throwaway directory. Returns what it wrote."""
    workdir = Path(tempfile.mkdtemp(prefix="arm-opencode-"))
    try:
        (workdir / "opencode.json").write_text(json.dumps(CONFIG, indent=2), encoding="utf-8")
        command = [binary, "run", "--standalone", "--auto", "--archived",
                   "--format", "json", "-m", model, prompt]
        started = time.monotonic()
        try:
            completed = subprocess.run(command, cwd=str(workdir), env=workspace_env(),
                                       capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise ProviderError(f"opencode did not finish within {timeout}s") from exc
        except OSError as exc:
            raise ProviderError(f"could not run opencode: {exc}") from exc
        files = {}
        for path in sorted(workdir.rglob("*.py")):
            files[str(path.relative_to(workdir))] = path.read_text(encoding="utf-8", errors="replace")
        return {
            "returncode": completed.returncode,
            "stdout": completed.stdout or "",
            "stderr": completed.stderr or "",
            "files": files,
            "seconds": round(time.monotonic() - started, 1),
        }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def run_opencode_workspace(*, binary, model, prompt, timeout, workspace, session=None):
    """Run OpenCode inside an existing candidate checkout and report changed files.

    ``session`` names the OpenCode session: a later call with the same name
    continues it, so a long evolution can be carried over more than one time
    slice without losing what the model already did.
    """
    root = Path(workspace).resolve()
    config_path = root / "opencode.json"
    if config_path.exists():
        raise ProviderError("candidate already contains opencode.json; refusing to overwrite it")
    before = {}
    for path in root.rglob("*.py"):
        if any(part in {".git", ".arm", "__pycache__"} for part in path.parts):
            continue
        before[str(path.relative_to(root))] = path.read_bytes()
    try:
        config_path.write_text(json.dumps(CONFIG, indent=2), encoding="utf-8")
        command = [binary, "run", "--standalone", "--auto", "--archived",
                   "--format", "json", "-m", model]
        if session:
            command += ["--session", session]
        command.append(prompt)
        started = time.monotonic()
        try:
            completed = subprocess.run(command, cwd=str(root), env=workspace_env(),
                                       capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise ProviderError(f"opencode did not finish within {timeout}s") from exc
        except OSError as exc:
            raise ProviderError(f"could not run opencode: {exc}") from exc
        after = {}
        for path in root.rglob("*.py"):
            if any(part in {".git", ".arm", "__pycache__"} for part in path.parts):
                continue
            after[str(path.relative_to(root))] = path.read_bytes()
        changed = sorted(name for name in set(before) | set(after)
                         if before.get(name) != after.get(name))
        return {"returncode": completed.returncode,
                "stdout": completed.stdout or "", "stderr": completed.stderr or "",
                "changed_files": changed, "session": session,
                "seconds": round(time.monotonic() - started, 1)}
    finally:
        config_path.unlink(missing_ok=True)


class OpenCodeProvider(Provider):
    name = "opencode"
    makes_network_calls = True
    supports_repair = True
    supports_escalation = True

    def __init__(self, binary=None, model=None, max_calls=None, timeout=None, runner=None,
                 workspace_runner=None):
        self.binary = (binary if binary is not None else
                       os.environ.get("ARM_OPENCODE_BIN") or shutil.which("opencode"))
        self.model = model or os.environ.get("ARM_OPENCODE_MODEL", DEFAULT_MODEL)
        self.strong_model = os.environ.get("ARM_OPENCODE_STRONG_MODEL", DEFAULT_STRONG_MODEL)
        self.max_calls = int(max_calls if max_calls is not None
                             else _env_int("ARM_OPENCODE_MAX_CALLS", DEFAULT_MAX_CALLS))
        self.timeout = int(timeout if timeout is not None
                           else _env_int("ARM_OPENCODE_TIMEOUT", DEFAULT_TIMEOUT))
        self._runner = runner or run_opencode
        self._workspace_runner = workspace_runner or run_opencode_workspace
        self.calls = 0
        self.reserved = 0
        self.call_log = []
        self.task_id = None
        self.last_model = None

    # -- bookkeeping -----------------------------------------------------
    @property
    def installed(self) -> bool:
        return bool(self.binary)

    def start_task(self, task_id=None) -> None:
        self.calls = 0
        self.call_log = []
        self.task_id = task_id
        self.last_model = None

    def reserve_calls(self, count: int = 1) -> None:
        """Hold calls back so a retry cannot take the slot the reduced route needs."""
        self.reserved = max(0, int(count))

    def release_reservation(self) -> None:
        self.reserved = 0

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<OpenCodeProvider model={self.model} calls={self.calls}/{self.max_calls}>"

    # -- the interface ---------------------------------------------------
    def plan(self, task) -> dict:
        """No model call here: OpenCode is asked for tool code and nothing else."""
        return {
            "provider": self.name,
            "model": self.model,
            "call_cap": self.max_calls,
            "command": task.command,
            "acceptance": task.acceptance_summary(),
            "steps": list(PLAN_STEPS),
        }

    def build(self, need: dict, acceptance: dict | None = None) -> BuildResult:
        return self._ask("build", build_prompt(need, acceptance), need)

    def repair(self, need: dict, acceptance: dict | None = None, code: str = "",
               failure: str = "") -> BuildResult:
        if not (failure or "").strip():
            raise ProviderError("refusing to ask for a repair without the gate output")
        prompt = build_repair_prompt(need, acceptance, code, failure)
        return self._ask("repair", prompt, need)

    def escalate(self, need: dict, acceptance: dict | None = None, code: str = "",
                 failure: str = "") -> BuildResult:
        if not (failure or "").strip():
            raise ProviderError("refusing to escalate without the gate output")
        prompt = build_repair_prompt(need, acceptance, code, failure)
        return self._ask("stronger model", prompt, need, model=self.strong_model)

    def rebuild(self, need: dict, acceptance: dict | None = None, previous: str = "") -> BuildResult:
        return self._ask("different method", build_different_prompt(need, acceptance, previous), need)

    def reduce(self, need: dict, acceptance: dict | None = None, failure: str = "") -> BuildResult:
        return self._ask("reduced tool", build_reduced_prompt(need, acceptance, failure), need)

    def evolve_architecture(self, workspace, prompt: str, session=None) -> dict:
        """Let OpenCode edit ARM source only inside the isolated candidate workspace.

        Pass the ``session`` a previous call returned to continue that session.
        """
        if not self.binary:
            raise ProviderError("opencode is not installed; source evolution requires OpenCode")
        if self.calls >= self._allowed_calls():
            raise ProviderError(self._cap_message())
        model = self.model
        self.calls += 1
        self.last_model = model
        result = self._workspace_runner(binary=self.binary, model=model, prompt=prompt,
                                        timeout=self.timeout, workspace=workspace,
                                        session=session)
        self.call_log.append({
            "call": self.calls, "step": "architecture evolution", "model": model,
            "returncode": result.get("returncode"),
            "seconds": result.get("seconds"),
            "changed_files": result.get("changed_files", []),
        })
        if result.get("returncode") != 0:
            detail = _tail(result.get("stderr") or result.get("stdout") or "")
            raise ProviderError(f"opencode source evolution exited with {result.get('returncode')}: {detail}")
        if not result.get("changed_files"):
            raise ProviderError("opencode proposed no source changes; no candidate improvement to evaluate")
        return {"model": model, "changed_files": result["changed_files"],
                "seconds": result.get("seconds"), "returncode": 0,
                "session": result.get("session") or session}

    # -- one call, capped ------------------------------------------------
    def _ask(self, step: str, prompt: str, need: dict, model: str | None = None) -> BuildResult:
        if not self.binary:
            raise ProviderError(
                "opencode is not installed, so the opencode provider cannot write a tool; "
                "install it (npm i -g @opencode/cli) or run with another --provider"
            )
        if self.calls >= self._allowed_calls():
            raise ProviderError(self._cap_message())
        model = model or self.model
        self.calls += 1
        self.last_model = model
        result = self._runner(binary=self.binary, model=model, prompt=prompt, timeout=self.timeout)
        self.call_log.append({
            "call": self.calls,
            "step": step,
            "model": model,
            "returncode": result.get("returncode"),
            "seconds": result.get("seconds"),
            "files": sorted((result.get("files") or {})),
        })
        if result.get("returncode") != 0:
            detail = _tail(result.get("stderr") or result.get("stdout") or "")
            raise ProviderError(f"opencode exited with {result.get('returncode')}: {detail}")
        files = result.get("files") or {}
        if not files:
            raise ProviderError("opencode wrote no Python file")
        if len(files) > 1:
            raise ProviderError(
                "opencode wrote more than one file ("
                + ", ".join(sorted(files))
                + "); the build asks for exactly one"
            )
        contents = next(iter(files.values()))
        tool = validate_tool({"path": slug(need.get("capability")) + ".py", "contents": contents})
        capability = need.get("capability") or "unnamed gap"
        return BuildResult(
            name=tool["name"],
            code=tool["contents"],
            entry="run",
            purpose=f"Built by OpenCode for the gap: {capability}.",
            inputs=["text: str", "params: dict"],
            outputs=["dict with output: str"],
            keywords=list(need.get("keywords") or []),
            params=dict(need.get("params") or {}),
            licence="in-repo (no separate licence)",
            source=f"built by ARM via opencode provider (model {model}; gap: {capability})",
        )

    def _allowed_calls(self) -> int:
        """The cap minus what is held back for another route."""
        return max(0, self.max_calls - self.reserved)

    def _cap_message(self) -> str:
        message = (
            f"model call cap reached: {self.calls} of {self.max_calls} opencode runs used for "
            "this task"
        )
        if self.reserved:
            message += f" ({self.reserved} run(s) held for the reduced route)"
        return message + "; refusing to start another"
