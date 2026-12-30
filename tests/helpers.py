import shutil
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
COPY_DIRS = ("arm", "library", "tasks", "fixtures", "logs")


def make_root() -> Path:
    """A throwaway copy of the repository so tests never touch the real library."""
    root = Path(tempfile.mkdtemp(prefix="arm-test-"))
    for name in COPY_DIRS:
        source = REPO / name
        if source.exists():
            shutil.copytree(source, root / name,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (root / "logs").mkdir(exist_ok=True)
    (root / "library" / "tools").mkdir(parents=True, exist_ok=True)
    return root
