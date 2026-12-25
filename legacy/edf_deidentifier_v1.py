"""Retired entry point. The legacy text writer could corrupt binary EDF headers.

The original implementation remains available in Git history. Use the current
application even when started through an old shortcut. Never start a batch
from the arguments of a legacy shortcut.
"""
if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from edf_deid.gui import main

    main()
