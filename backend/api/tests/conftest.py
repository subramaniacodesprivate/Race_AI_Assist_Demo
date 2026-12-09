import os
from pathlib import Path

os.environ.setdefault("VDVC_SPECS_DIR", str(Path(__file__).resolve().parents[3] / "specs"))
os.environ.setdefault("AWS_DEFAULT_REGION", "eu-central-1")
