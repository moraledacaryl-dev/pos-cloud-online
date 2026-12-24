"""Check the source snapshot used by the course before a native build."""

import hashlib
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
contract = json.loads((root / "docs/training/source-contract.json").read_text(encoding="utf-8"))
for name, expected in contract["protected_files"].items():
    path = root / name
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise SystemExit(
            "Review the course against the changed POS source before packaging: " + name
        )
sys.path.insert(0, str(root / "backend"))
from training.curriculum import BREAKFAST_PREVIEW_LESSONS, LESSONS, SOURCE, VERSION

# Live feature confirmation does not imply staff training approval.
assert SOURCE == contract["production_commit"]
candidate = contract["candidate_review"]
assert candidate["state"] == "live_feature_owner_training_preview_only"
assert candidate["activation_confirmed"] is True and candidate["training_publication"] is False
assert candidate["source_commit"] == SOURCE
draft = (root / candidate["lesson_draft"]).read_text(encoding="utf-8")
assert "owner review only (live feature, practice preview)" in draft
assert {row["id"] for row in BREAKFAST_PREVIEW_LESSONS} == {"BF-CASHIER-01", "BF-KITCHEN-01"}
for lesson_id in ("BF-RECEPTION-01", "BF-CASHIER-01", "BF-KITCHEN-01"):
    assert lesson_id in draft and all(row["id"] != lesson_id for row in LESSONS)
print("Owner training preview only; existing employee course unchanged:", candidate["source_commit"])
assert len({l["id"] for l in LESSONS}) == len(LESSONS) == 45
for lesson in LESSONS + BREAKFAST_PREVIEW_LESSONS:
    assert len(lesson["steps"]) >= 3 and lesson["correct"] not in lesson["wrong"]
    assert len({lesson["correct"], *lesson["wrong"]}) == 3
    assert len(lesson["rule"]) < 250
print("Training source contract passed:", VERSION, SOURCE)
