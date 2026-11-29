import hashlib
import json
import shutil
import subprocess
from pathlib import Path

root = Path(__file__).resolve().parents[2]
web = root / "frontend/.next/standalone"
if not (web / "server.js").is_file():
    raise SystemExit(
        "Build the training frontend with NEXT_PUBLIC_POS_TRAINING=1 first."
    )
shutil.copytree(
    root / "frontend/.next/static", web / ".next/static", dirs_exist_ok=True
)
shutil.copytree(root / "frontend/public", web / "public", dirs_exist_ok=True)
compiled = "".join(
    p.read_text(errors="ignore") for p in (web / ".next/static").rglob("*.js")
)
for copy in ["Get ready for your shift.", "Check my work", "HiddenOasisPOSTraining"]:
    if copy not in compiled:
        raise SystemExit("The compiled training interface is missing: " + copy)
source = subprocess.check_output(
    ["git", "rev-parse", "HEAD"], cwd=root, text=True
).strip()
(web / "pos-training-build.json").write_text(
    json.dumps(
        {
            "environment": "isolated-training",
            "source_commit": source,
            "build_sha256": hashlib.sha256(
                (web / ".next/BUILD_ID").read_bytes()
            ).hexdigest(),
        },
        indent=2,
    )
)
