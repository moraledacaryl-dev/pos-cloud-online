"""Build only on the target platform; never package a learner profile."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
subprocess.run(
    [sys.executable, str(root / "scripts/training/source-contract.py")], check=True
)
web = root / "frontend/.next/standalone"
if not (web / "pos-training-build.json").is_file():
    raise SystemExit("The verified training web build is required.")
stage = root / "build/pos-training-runtime"
stage.mkdir(parents=True, exist_ok=True)
node = stage / ("node.exe" if os.name == "nt" else "node")
shutil.copy2(shutil.which("node"), node)
if (
    subprocess.check_output([str(node), "--version"], text=True).strip().split(".")[0]
    != "v24"
):
    raise SystemExit("Build with Node 24.")
for folder in (web, root / "backend/app", root / "backend/training"):
    for p in folder.rglob("*"):
        if p.is_file() and (
            p.name.startswith(".env")
            or p.suffix in {".sqlite", ".db"}
            or p.name in {"session-key", "trainer-key"}
        ):
            raise SystemExit("Private state cannot enter the package: " + str(p))
(stage / "runtime-source.json").write_text(
    json.dumps(
        {
            "node_sha256": hashlib.sha256(node.read_bytes()).hexdigest(),
            "node_version": subprocess.check_output(
                [str(node), "--version"], text=True
            ).strip(),
        }
    )
)
args = [
    sys.executable,
    "-m",
    "PyInstaller",
    "--noconfirm",
    "--clean",
    "--onedir",
    "--windowed",
    "--name",
    "Hidden Oasis POS Training",
    "--paths",
    str(root / "backend"),
    "--collect-submodules",
    "app",
    "--collect-submodules",
    "training",
    "--exclude-module",
    "training.tests",
    "--copy-metadata",
    "opentelemetry-api",
    "--collect-submodules",
    "uvicorn",
    "--collect-submodules",
    "sqlalchemy",
    "--collect-submodules",
    "tzdata",
    "--collect-data",
    "tzdata",
    "--add-data",
    str(stage) + os.pathsep + "runtime",
    "--add-data",
    str(web) + os.pathsep + "frontend/.next/standalone",
    str(root / "scripts/start-pos-training.py"),
]
subprocess.run(args, cwd=root, check=True)
if sys.platform == "darwin":
    app = root / "dist/Hidden Oasis POS Training.app"
    subprocess.run(
        ["codesign", "--force", "--deep", "--sign", "-", str(app)], check=True
    )
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)
