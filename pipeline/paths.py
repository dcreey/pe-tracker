import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
DATA = Path(os.environ.get("DATA_ROOT", ROOT / "data"))
RAW = DATA / "raw"
STAGED = DATA / "staged"
OUT = DATA / "out"
SHARED = STAGED / "_shared"


def ensure(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def cfg(name: str):
    return yaml.safe_load((CONFIG / name).read_text())
