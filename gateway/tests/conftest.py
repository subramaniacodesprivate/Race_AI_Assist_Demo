import os
from pathlib import Path

os.environ.setdefault("VDVC_SPECS_DIR", str(Path(__file__).resolve().parents[2] / "specs"))
