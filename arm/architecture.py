"""Static, inspectable model of ARM's Python module architecture.

The report is derived from source imports and AST structure; it does not claim
runtime call-graph completeness.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path


def _module_name(root: Path, path: Path) -> str:
    relative = path.relative_to(root).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _relative_prefix(package: str, level: int) -> list[str]:
    base = package.split(".")
    keep = max(0, len(base) - level + 1)
    return base[:keep]


def _imports(tree: ast.AST, module: str, package: str) -> list[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                prefix = _relative_prefix(package, node.level)
                if node.module:
                    prefix.extend(node.module.split("."))
                if prefix:
                    found.add(".".join(prefix))
            elif node.module:
                found.add(node.module)
    # Importing `pkg.sub` runs `pkg/__init__.py` first, so a module that lives in
    # a subpackage and imports one of that subpackage's own modules depends on
    # the subpackage itself. Without this edge the import form alone can hide a
    # cycle: `from arm.providers import adapters` and
    # `import arm.providers.adapters as adapters` initialise the package in the
    # same order, but only the first one used to show the edge.
    if package.count(".") >= 1 and module != package:
        if any(item.startswith(package + ".") for item in found):
            found.add(package)
    return sorted(found)


def _relative_submodules(tree: ast.AST, package: str, known: set[str]) -> list[str]:
    """Resolve ``from . import x`` to the submodule it names.

    Without this, that form records only the package itself, so the edge to the
    submodule is lost and a dependency cycle that runs through it is invisible.
    An alias that is not a module of this tree is left out.
    """
    extra = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level and node.module is None:
            prefix = _relative_prefix(package, node.level)
            for alias in node.names:
                candidate = ".".join(prefix + [alias.name])
                if candidate in known:
                    extra.add(candidate)
    return sorted(extra)


def _cyclic_components(graph: dict[str, list[str]]) -> list[list[str]]:
    """Strongly connected components with more than one module, or a self-loop."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    components: list[list[str]] = []
    counter = [0]

    def strongconnect(node):
        index[node] = low[node] = counter[0]
        counter[0] += 1
        stack.append(node)
        on_stack.add(node)
        for dep in graph.get(node, []):
            if dep not in index:
                strongconnect(dep)
                low[node] = min(low[node], low[dep])
            elif dep in on_stack:
                low[node] = min(low[node], index[dep])
        if low[node] == index[node]:
            component = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.append(member)
                if member == node:
                    break
            component.sort()
            if len(component) > 1 or node in graph.get(node, []):
                components.append(component)

    for node in sorted(graph):
        if node not in index:
            strongconnect(node)
    return sorted(components)


#: Widened monitoring thresholds. The legacy thresholds above (500 lines, 4
#: internal imports) stay exactly as they are, so the benchmark's penalty remains
#: comparable with gen3 to gen6. This second pass runs over every module in the
#: repository, with rules that catch defects the legacy ones miss: the size of a
#: module, the length of one function, and the width of its public surface.
#: Thresholds are absolute and fixed here rather than tuned per generation.
WIDENED = {"module_lines": 300, "function_lines": 80, "definitions": 12}

SEVERITY_WEIGHT = {"high": 3, "medium": 1, "low": 0}


def _longest_function(tree: ast.AST) -> dict | None:
    longest = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            length = (node.end_lineno or node.lineno) - node.lineno + 1
            if longest is None or length > longest["lines"]:
                longest = {"name": node.name, "lines": length}
    return longest


def _widen(modules: list[dict]) -> list[dict]:
    """Findings from the widened pass, kept separate from the legacy findings."""
    findings = []
    for item in modules:
        if item.get("parse_error"):
            continue
        if item["lines"] >= WIDENED["module_lines"]:
            findings.append({"code": "large_module_widened", "severity": "medium",
                             "module": item["module"],
                             "evidence": f'{item["lines"]} source lines, threshold {WIDENED["module_lines"]}',
                             "recommendation": "Review cohesive responsibilities and extract independently testable units."})
        longest = item.get("longest_function") or {}
        if longest.get("lines", 0) >= WIDENED["function_lines"]:
            findings.append({"code": "long_function_widened", "severity": "medium",
                             "module": item["module"],
                             "evidence": f'{longest["name"]} is {longest["lines"]} lines, threshold {WIDENED["function_lines"]}',
                             "recommendation": "Give the function one responsibility and name the steps it hides."})
        if item.get("definitions", 0) >= WIDENED["definitions"]:
            findings.append({"code": "wide_public_surface", "severity": "low",
                             "module": item["module"],
                             "evidence": f'{item["definitions"]} top-level definitions, threshold {WIDENED["definitions"]}',
                             "recommendation": "Group related definitions into a module whose name says what they do."})
    return findings


def protection_rules(protected_files, protected_prefixes, protected_evidence=()) -> dict:
    return {"protected_files": set(protected_files),
            "protected_prefixes": tuple(protected_prefixes),
            "protected_evidence": set(protected_evidence)}


def is_protected_path(path: str, rules: dict) -> bool:
    path = str(path)
    if path in rules.get("protected_evidence", set()):
        return True
    if path in rules.get("protected_files", set()):
        return True
    return any(path.startswith(prefix) for prefix in rules.get("protected_prefixes", ()))


def _module_path(module: str) -> str:
    return module.replace(".", "/") + ".py"


def classify_findings(report: dict, rules: dict) -> dict:
    """Split every finding into actionable and protected, keeping all of them.

    Monitoring and fixability are different facts. A protected finding is still a
    defect and still counts in the legacy penalty; it is only excluded from the
    separate measure of what a candidate could actually fix. Nothing here hides a
    finding or lowers a penalty: the legacy penalty is recomputed from the same
    list it always used.
    """
    def tagged(items):
        out = []
        for item in items:
            entry = dict(item)
            entry["protection"] = ("protected"
                                   if is_protected_path(_module_path(item.get("module", "")), rules)
                                   else "actionable")
            out.append(entry)
        return out

    legacy = tagged(report.get("findings", []))
    widened = tagged(report.get("widened_findings", []))
    return {
        "all": legacy,
        "actionable": [item for item in legacy if item["protection"] == "actionable"],
        "protected": [item for item in legacy if item["protection"] == "protected"],
        "widened": widened,
        "actionable_widened": [item for item in widened if item["protection"] == "actionable"],
        "protected_widened": [item for item in widened if item["protection"] == "protected"],
    }


def evaluation_summary(report: dict, rules: dict) -> dict:
    """The legacy penalty, unchanged, beside a separate measure of fixable defects."""
    classified = classify_findings(report, rules)

    def penalty(items):
        return sum(SEVERITY_WEIGHT.get(item.get("severity"), 1) for item in items)

    return {
        "legacy_penalty": penalty(classified["all"]),
        "protected_penalty": penalty(classified["protected"]),
        "actionable_penalty": penalty(classified["actionable"]),
        "actionable_findings": [f'{item["code"]}:{item["module"]}' for item in classified["actionable"]],
        "protected_findings": [f'{item["code"]}:{item["module"]}' for item in classified["protected"]],
        "actionable_opportunities": [f'{item["code"]}:{item["module"]}'
                                     for item in classified["actionable"] + classified["actionable_widened"]],
        "protected_opportunities": [f'{item["code"]}:{item["module"]}'
                                    for item in classified["protected"] + classified["protected_widened"]],
        "thresholds": dict(WIDENED),
    }


def inspect_architecture(root) -> dict:
    """Return modules, statically observed imports, and deterministic findings."""
    root = Path(root).resolve()
    files = sorted((root / "arm").rglob("*.py")) if (root / "arm").exists() else []
    modules = []
    known = set()
    for path in files:
        name = _module_name(root, path)
        known.add(name)
    for path in files:
        name = _module_name(root, path)
        source = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source, filename=str(path))
        except SyntaxError as exc:
            modules.append({"module": name, "path": str(path.relative_to(root)),
                            "parse_error": str(exc), "imports": [], "lines": len(source.splitlines())})
            continue
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        imports = _imports(tree, name, package)
        imports = sorted(set(imports) | set(_relative_submodules(tree, package, known)))
        internal = sorted(item for item in imports if item == "arm" or item.startswith("arm."))
        modules.append({
            "module": name, "path": str(path.relative_to(root)), "imports": imports,
            "internal_imports": internal, "lines": len(source.splitlines()),
            "top_level_classes": sorted(node.name for node in tree.body if isinstance(node, ast.ClassDef)),
            "top_level_functions": sorted(node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))),
            "definitions": sum(1 for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))),
            "longest_function": _longest_function(tree),
        })

    graph = {item["module"]: [dep for dep in item.get("internal_imports", [])
                              if dep in known and dep != item["module"]] for item in modules}
    findings = []
    for item in modules:
        if item.get("parse_error"):
            findings.append({"code": "parse_error", "severity": "high", "module": item["module"],
                             "evidence": item["parse_error"],
                             "recommendation": "Repair syntax before relying on the architecture model."})
        if item["lines"] > 500:
            findings.append({"code": "large_module", "severity": "medium", "module": item["module"],
                             "evidence": f'{item["lines"]} source lines',
                             "recommendation": "Review cohesive responsibilities and extract independently testable units."})
        if len(item.get("internal_imports", [])) >= 4:
            findings.append({"code": "high_fan_out", "severity": "medium", "module": item["module"],
                             "evidence": f'{len(item["internal_imports"])} internal imports',
                             "recommendation": "Review dependency direction and reduce coupling where responsibilities permit."})

    # One finding per cyclic component, not one per simple cycle. A package whose
    # __init__ imports its own modules while those modules import each other
    # holds several simple cycles at once; they are one defect with one fix, and
    # listing each of them counted the same defect several times.
    for component in _cyclic_components(graph):
        findings.append({"code": "dependency_cycle", "severity": "high",
                         "module": component[0],
                         "evidence": "component of " + str(len(component)) + ": "
                                     + ", ".join(component),
                         "recommendation": "Break the cycle by extracting a shared contract or reversing the dependency."})

    widened = _widen(modules)
    modules.sort(key=lambda item: item["module"])
    return {
        "schema_version": 1,
        "scope": "static Python import and AST inspection under arm/",
        "limitations": ["Dynamic imports and runtime call edges are not inferred.",
                        "Import presence does not prove execution or coupling at runtime."],
        "summary": {"python_modules": len(modules), "internal_edges": sum(map(len, graph.values())),
                    "findings": len(findings), "widened_findings": len(widened)},
        "modules": modules,
        "dependency_graph": graph,
        "findings": findings,
        "widened_findings": widened,
    }


def write_architecture_report(root, output=None) -> Path:
    root = Path(root).resolve()
    target = Path(output) if output else root / "reports" / "architecture.json"
    if not target.is_absolute():
        target = root / target
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(inspect_architecture(root), indent=2, ensure_ascii=False) + "\n",
                      encoding="utf-8")
    return target


def reference_evaluation_summary(baseline_root, tree, rules: dict, timeout: int = 120,
                                 reference_root=None) -> dict:
    """The classification and the penalties, computed by the baseline's own code.

    ``evaluation_summary`` is only trustworthy when it is the evaluator's copy that
    runs it. A candidate that edits its own analyser, or its own idea of which
    paths are protected, cannot change this: the code and the rules are the
    baseline's, and only the tree under test is the candidate's.
    """
    import subprocess
    import sys

    baseline = Path(reference_root or baseline_root).resolve()
    payload = {"protected_files": sorted(rules.get("protected_files", set())),
               "protected_prefixes": list(rules.get("protected_prefixes", ())),
               "protected_evidence": sorted(rules.get("protected_evidence", set()))}
    script = (
        "import json, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from arm.architecture import inspect_architecture, evaluation_summary, protection_rules\n"
        "spec = json.loads(sys.argv[3])\n"
        "rules = protection_rules(spec['protected_files'], spec['protected_prefixes'],\n"
        "                         spec['protected_evidence'])\n"
        "print(json.dumps(evaluation_summary(inspect_architecture(sys.argv[2]), rules)))\n"
    )
    completed = subprocess.run([sys.executable, "-c", script, str(baseline),
                                str(Path(tree).resolve()), json.dumps(payload)],
                               capture_output=True, text=True, timeout=timeout, check=False,
                               cwd=str(baseline))
    if completed.returncode:
        raise RuntimeError("reference evaluation failed: "
                           + (completed.stderr or completed.stdout)[-2000:])
    return json.loads(completed.stdout)


def operational_import_check(baseline_root, candidate_root,
                             target: str = "arm.providers.adapters",
                             timeout: int = 60) -> dict:
    """Load one module of each tree in a fresh interpreter and compare the result.

    The probe is run from the baseline copy, so a candidate cannot change the
    probe that judges it; only the tree it imports is the candidate's.
    """
    import subprocess
    import sys

    baseline = Path(baseline_root).resolve()
    candidate = Path(candidate_root).resolve()
    probe_path = baseline / "arm" / "import_probe.py"
    if not probe_path.is_file():
        return {"passed": False, "reason": "no import probe in the baseline",
                "target": target}
    results = {}
    for label, tree in (("baseline", baseline), ("candidate", candidate)):
        try:
            completed = subprocess.run(
                [sys.executable, str(probe_path), str(tree), target],
                capture_output=True, text=True, timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            return {"passed": False, "reason": f"{label} probe could not run: {exc}",
                    "target": target}
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError:
            payload = {"error": (completed.stderr or completed.stdout)[-800:],
                       "loaded_count": None, "reentrant_count": None, "ok": False}
        payload["returncode"] = completed.returncode
        results[label] = payload
    before, after = results["baseline"], results["candidate"]
    reasons = []
    if after.get("error"):
        reasons.append("candidate_does_not_load")
    if (after.get("reentrant_count") or 0) > (before.get("reentrant_count") or 0):
        reasons.append("more_reentrant_imports_than_baseline")
    if (after.get("loaded_count") or 0) > (before.get("loaded_count") or 0):
        reasons.append("more_modules_loaded_than_baseline")
    return {
        "target": target,
        "baseline": {key: before.get(key) for key in
                     ("ok", "loaded_count", "reentrant_count", "reentrant_imports", "error", "returncode")},
        "candidate": {key: after.get(key) for key in
                      ("ok", "loaded_count", "reentrant_count", "reentrant_imports", "error", "returncode")},
        "reasons": reasons,
        "passed": not reasons,
    }


def reference_architecture(baseline_root, tree, timeout: int = 120,
                           reference_root=None) -> dict:
    """Inspect a tree with the baseline's detector, not the tree's own.

    A candidate may improve its analyser; the verdict still has to come from the
    reference one, or a candidate could resolve a finding by weakening the rule
    that reports it. Run from the baseline copy, over the tree under test.
    """
    import subprocess
    import sys

    baseline = Path(reference_root or baseline_root).resolve()
    tree_path = Path(tree).resolve()
    script = (
        "import json, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from arm.architecture import inspect_architecture\n"
        "print(json.dumps(inspect_architecture(sys.argv[2])))\n"
    )
    completed = subprocess.run([sys.executable, "-c", script, str(baseline), str(tree_path)],
                               capture_output=True, text=True, timeout=timeout, check=False,
                               cwd=str(baseline))
    if completed.returncode:
        raise RuntimeError("reference architecture inspection failed: "
                           + (completed.stderr or completed.stdout)[-2000:])
    return json.loads(completed.stdout)
