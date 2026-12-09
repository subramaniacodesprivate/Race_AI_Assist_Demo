import os
from pathlib import Path

# Tests run against the repository's single source of truth.
os.environ.setdefault("VDVC_SPECS_DIR", str(Path(__file__).resolve().parents[2] / "specs"))
