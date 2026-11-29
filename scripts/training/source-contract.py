"""Check the source snapshot used by the course before a native build."""

import hashlib
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
contract = json.loads((root / "docs/training/source-contract.json").read_text())
for name, expected in contract["protected_files"].items():
    path = root / name
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise SystemExit(
            "Review the course against the changed POS source before packaging: " + name
        )
sys.path.insert(0, str(root / "backend"))
from training.curriculum import LESSONS, SOURCE, VERSION

assert SOURCE == contract["production_commit"]
assert len({l["id"] for l in LESSONS}) == len(LESSONS) == 44
for lesson in LESSONS:
    assert len(lesson["steps"]) >= 3 and lesson["correct"] not in lesson["wrong"]
    assert len({lesson["correct"], *lesson["wrong"]}) == 3
    assert len(lesson["rule"]) < 250
print("Training source contract passed:", VERSION, SOURCE)
