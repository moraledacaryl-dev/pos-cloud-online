import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "backend"))
from training.curriculum import LESSONS, SOURCE, VERSION

arch = platform.machine()
name = (
    "pos-training-"
    + ("windows" if os.name == "nt" else "macos")
    + "-"
    + arch
    + "-unsigned"
)
archive = root / "dist" / (name + ".zip")
if os.name == "nt":
    shutil.make_archive(
        str(archive.with_suffix("")), "zip", root / "dist", "Hidden Oasis POS Training"
    )
else:
    app = root / "dist/Hidden Oasis POS Training.app"
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)
    subprocess.run(
        ["ditto", "-c", "-k", "--keepParent", str(app), str(archive)], check=True
    )
for filename in ("START-HERE.txt", "TRAINER.md"):
    shutil.copy2(root / "docs/training" / filename, root / "dist" / filename)
commit = subprocess.check_output(
    ["git", "rev-parse", "HEAD"], cwd=root, text=True
).strip()
release = {
    "application": "Hidden Oasis POS Training",
    "course_version": VERSION,
    "lessons": len(LESSONS),
    "production_baseline": SOURCE,
    "source_commit": commit,
    "platform": platform.system(),
    "architecture": arch,
    "package": archive.name,
    "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
    "signing": "Unsigned distribution; macOS ad-hoc signature only",
    "verification": json.loads((root / "dist/TRAINING-VERIFICATION.json").read_text()),
}
(root / "dist/RELEASE.json").write_text(json.dumps(release, indent=2) + "\n")
(root / "dist/SHA256SUMS.txt").write_text(
    release["sha256"] + "  " + archive.name + "\n"
)
