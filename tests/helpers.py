import shutil
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
COPY_DIRS = ("arm", "library", "tasks", "fixtures", "logs")


def make_root() -> Path:
    """A throwaway copy of the repository with an empty library and an empty log.

    The copy starts clean whatever the checkout happens to contain, so a local
    run of the example tasks can never change what the tests see.
    """
    root = Path(tempfile.mkdtemp(prefix="arm-test-"))
    for name in COPY_DIRS:
        source = REPO / name
        if source.exists():
            shutil.copytree(source, root / name,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.jsonl"))
    (root / "logs").mkdir(exist_ok=True)
    tools = root / "library" / "tools"
    if tools.exists():
        shutil.rmtree(tools)
    tools.mkdir(parents=True, exist_ok=True)
    (root / "library").mkdir(parents=True, exist_ok=True)
    (root / "library" / "manifest.json").write_text('{"version": 1, "tools": []}\n', encoding="utf-8")
    return root
