"""Entrypoint script for marina_notifier."""

from pathlib import Path
import sys

# Ensure 'src' is importable when invoking `python main.py` directly.
SRC_DIR = Path(__file__).resolve().parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from marina_notifier.runner import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
