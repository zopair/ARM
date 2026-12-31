"""A workspace-editing provider over any OpenAI-compatible chat endpoint.

ARM's cycle needs an agent that edits several files in a workspace, runs, and can
be asked again. The OpenCode provider does that with its own tool loop. This does it
over a plain chat completion: the model is asked for a JSON list of whole-file
writes, and the provider applies only the ones that are inside the workspace and
outside the protected paths. Everything else is refused and reported.

Deliberately narrow:

- Whole-file writes only. A partial patch that fails to apply halfway leaves a tree
  nobody can explain, and this provider's job is to leave a tree a reviewer can read.
- A path outside the workspace, an absolute path, a symlink escape, or a protected
  path is refused rather than cleaned up.
- The model's answer is parsed strictly. Unparseable output produces no changes and
  an error string, never a guess.

It is not wired into the self-development cycle yet: a provider that drives the one
real cycle has to be reviewed and exercised on its own first.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from arm.providers.base import BuildResult, Provider

DEFAULT_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
DEFAULT_MODEL = "gemini-3-flash-preview"

INSTRUCTION = (
    "You are editing a Python repository checkout. Answer with ONE JSON object and "
    "nothing else, in this shape: {\"files\": [{\"path\": \"arm/module.py\", "
    "\"content\": \"<complete file contents>\"}], \"summary\": \"<one line>\"}. "
    "Rules: every path is relative to the repository root; write complete files, not "
    "diffs; do not touch tests/, .github/, fixtures/, evaluation/, arm/benchmark.py, "
    "arm/self_development.py, arm/architecture.py, arm/cli.py, arm/sandbox.py, "
    "arm/gates.py, arm/versions.py, arm/reference.py or reports/versions.json; keep "
    "Python 3.10 compatible; if you cannot make a defensible change, answer "
    "{\"files\": [], \"summary\": \"<why not>\"}."
)

#: A local copy is kept so the module still works standalone, but the authority is
#: the integrity gate's own lists: a hand-copied subset let a model write to
#: arm/evolution.py, which the gate refuses. Refusing early and refusing for the
#: same reasons are different things, and this must be the same list.
FALLBACK_PREFIXES = ("tests/", ".github/", "fixtures/", "evaluation/")
FALLBACK_FILES = ("arm/benchmark.py", "arm/self_development.py", "arm/architecture.py",
                  "arm/cli.py", "arm/sandbox.py", "arm/gates.py", "arm/versions.py",
                  "arm/reference.py", "arm/tracks.py", "arm/evolution.py",
                  "arm/import_probe.py", "arm/providers/opencode.py",
                  "requirements-dev.txt", "reports/versions.json")


def protected_sets():
    """The gate's own protected lists, so this provider refuses what the gate refuses."""
    try:
        from arm.self_development import PROTECTED_EVIDENCE, PROTECTED_FILES, PROTECTED_PREFIXES
        return (tuple(PROTECTED_PREFIXES), tuple(PROTECTED_FILES) + tuple(PROTECTED_EVIDENCE))
    except Exception:  # the provider must still work where the gate is absent
        return FALLBACK_PREFIXES, FALLBACK_FILES


class WorkspaceWriteError(ValueError):
    pass


def _strip_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        first = text.find("\n")
        text = text[first + 1:] if first != -1 else text
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    return text.strip()


def parse_writes(answer: str) -> dict:
    """Read the model's answer strictly. No answer is a valid answer; nonsense is not."""
    try:
        payload = json.loads(_strip_fence(answer))
    except json.JSONDecodeError as exc:
        raise WorkspaceWriteError(f"answer is not JSON: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("files"), list):
        raise WorkspaceWriteError("answer has no files list")
    return payload


def check_path(relative: str, workspace) -> str:
    """Refuse anything that is not a plain relative path inside the workspace."""
    if not isinstance(relative, str) or not relative.strip():
        raise WorkspaceWriteError("empty path")
    candidate = Path(relative)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise WorkspaceWriteError(f"path escapes the workspace: {relative}")
    normalised = candidate.as_posix()
    prefixes, files = protected_sets()
    if normalised in files or any(normalised.startswith(p) for p in prefixes):
        raise WorkspaceWriteError(f"protected path: {normalised}")
    resolved = (Path(workspace) / normalised).resolve()
    root = Path(workspace).resolve()
    if root not in resolved.parents and resolved != root:
        raise WorkspaceWriteError(f"path escapes the workspace: {relative}")
    return normalised


class OpenAIWorkspaceProvider(Provider):
    name = "openai_workspace"
    makes_network_calls = True
    supports_repair = False
    supports_escalation = False

    def __init__(self, endpoint=None, model=None, key_env="GEMINI_API_KEY",
                 transport=None, timeout=120, environ=None):
        self.endpoint = endpoint or DEFAULT_ENDPOINT
        self.model = os.environ.get("ARM_OPENAI_MODEL") or model or DEFAULT_MODEL
        self.key_env = key_env
        self.transport = transport or self._post
        self.timeout = int(os.environ.get("ARM_OPENAI_TIMEOUT", timeout))
        self.environ = environ if environ is not None else os.environ

    def _post(self, url: str, body: bytes, headers: dict) -> dict:
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
            raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc

    def ask(self, prompt: str) -> str:
        key = self.environ.get(self.key_env)
        if not key:
            raise RuntimeError(f"{self.key_env} is not set")
        body = json.dumps({
            "model": self.model,
            "messages": [{"role": "system", "content": INSTRUCTION},
                         {"role": "user", "content": prompt}],
            "temperature": 0.2,
        }).encode("utf-8")
        answer = self.transport(self.endpoint, body,
                                {"Authorization": f"Bearer {key}",
                                 "Content-Type": "application/json"})
        try:
            return answer["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"unexpected response shape: {exc}") from exc

    def evolve_architecture(self, workspace, prompt: str, session=None) -> dict:
        """Ask for whole-file writes, apply the allowed ones, report what changed."""
        started = time.perf_counter()
        answer = self.ask(prompt)
        payload = parse_writes(answer)
        written, refused = [], []
        for item in payload["files"]:
            try:
                relative = check_path(item.get("path"), workspace)
            except WorkspaceWriteError as exc:
                refused.append({"path": item.get("path"), "reason": str(exc)})
                continue
            target = Path(workspace) / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(item.get("content") or "", encoding="utf-8")
            written.append(relative)
        return {"model": self.model, "changed_files": sorted(written),
                "refused": refused, "summary": payload.get("summary"),
                "session": session, "seconds": round(time.perf_counter() - started, 3)}

    def build(self, need: dict, acceptance: dict | None = None) -> BuildResult:
        raise NotImplementedError(
            "this provider edits a workspace; tool building uses the registry provider")
