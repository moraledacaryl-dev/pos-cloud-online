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

# Production course and reviewed candidate are separate; do not relabel a draft as live.
assert SOURCE == contract["production_commit"]
candidate = contract.get("candidate_review")
if candidate:
    assert candidate["state"] == "owner_review_only"
    assert candidate["activation_confirmed"] is False
    assert candidate["source_commit"] != SOURCE
    draft = (root / candidate["lesson_draft"]).read_text()
    assert "owner review only (not active)" in draft
    for lesson_id in ("BF-RECEPTION-01", "BF-CASHIER-01", "BF-KITCHEN-01"):
        assert lesson_id in draft and all(row["id"] != lesson_id for row in LESSONS)
    print("Reviewed candidate only; existing employee course unchanged:", candidate["source_commit"])
enrollment = contract.get("staff_enrollment_review")
if enrollment:
    assert enrollment["state"] == "owner_review_only"
    assert enrollment["activation_confirmed"] is False
    assert enrollment["media_approved"] is False
    assert enrollment["source_commit"] != SOURCE
    draft = (root / enrollment["lesson_draft"]).read_text()
    assert "owner review only (not active)" in draft
    for lesson_id in ("AUTH-OWNER-01", "AUTH-OWNER-02", "AUTH-STAFF-01"):
        assert lesson_id in draft and all(row["id"] != lesson_id for row in LESSONS)
    print("Reviewed enrollment candidate; employee course and media approval unchanged:", enrollment["source_commit"])
assert len({l["id"] for l in LESSONS}) == len(LESSONS) == 45
for lesson in LESSONS:
    assert len(lesson["steps"]) >= 3 and lesson["correct"] not in lesson["wrong"]
    assert len({lesson["correct"], *lesson["wrong"]}) == 3
    assert len(lesson["rule"]) < 250
print("Training source contract passed:", VERSION, SOURCE)
