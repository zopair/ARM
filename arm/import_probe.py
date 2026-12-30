"""Operational import probe: what actually happens when the package loads.

The static model in ``arm/architecture.py`` reads imports from the source. This
probe answers the other question: when Python loads a module of this tree, which
modules really run, and does one of them reach back into a module that is still
initialising. A cycle that only moved in the graph would still show up here.

Run it against a tree, in a fresh interpreter:

    python arm/import_probe.py <tree> arm.providers.adapters

It prints one JSON object and exits 0 when the load succeeded with no re-entrant
import, 1 otherwise. Nothing in it is specific to ARM's own modules: the target
is an argument, and only modules under the tree's top-level package are tracked.
"""
from __future__ import annotations

import builtins
import importlib.abc
import json
import sys


def probe(target: str, package_prefix: str) -> dict:
    stack: list[str] = []
    loaded: list[str] = []
    reentrant: list[dict] = []
    edges: list[list[str]] = []

    class Tracker(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if not fullname.startswith(package_prefix):
                return None
            spec = None
            for finder in list(sys.meta_path):
                if finder is self or not hasattr(finder, "find_spec"):
                    continue
                spec = finder.find_spec(fullname, path, target)
                if spec is not None:
                    break
            if spec is None or spec.loader is None or not hasattr(spec.loader, "exec_module"):
                return spec
            original = spec.loader.exec_module

            def exec_module(module, _original=original, _name=fullname):
                stack.append(_name)
                loaded.append(_name)
                try:
                    _original(module)
                finally:
                    stack.pop()

            spec.loader.exec_module = exec_module
            return spec

    tracker = Tracker()
    sys.meta_path.insert(0, tracker)
    real_import = builtins.__import__

    def spy(name, globals=None, locals=None, fromlist=(), level=0):
        requester = stack[-1] if stack else "<probe>"
        if requester.startswith(package_prefix):
            edges.append([requester, name])
            # A module asking for one that is still executing is the cycle
            # itself: it is being handed a half-initialised module. A parent
            # package being on the stack is not enough on its own, or every
            # sibling import inside a package init would count.
            if name in stack:
                reentrant.append({"requester": requester, "requested": name,
                                  "still_initialising": name})
        return real_import(name, globals, locals, fromlist, level)

    builtins.__import__ = spy
    error = None
    try:
        __import__(target)
    except Exception as exc:  # noqa: BLE001 - the failure itself is the finding
        error = f"{type(exc).__name__}: {exc}"
    finally:
        builtins.__import__ = real_import
        sys.meta_path.remove(tracker)

    return {
        "target": target,
        "loaded": sorted(set(loaded)),
        "loaded_count": len(set(loaded)),
        "reentrant_imports": reentrant,
        "reentrant_count": len(reentrant),
        "import_edges": len(edges),
        "error": error,
        "ok": error is None and not reentrant,
    }


def _prefixes(name: str) -> list[str]:
    """Every dotted parent of a module name, longest first."""
    parts = name.split(".")
    return [".".join(parts[:index]) for index in range(len(parts) - 1, 0, -1)]


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2:
        print("usage: python arm/import_probe.py <tree> <module>", file=sys.stderr)
        return 2
    tree, target = argv
    sys.path.insert(0, tree)
    package_prefix = target.split(".")[0]
    result = probe(target, package_prefix)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
