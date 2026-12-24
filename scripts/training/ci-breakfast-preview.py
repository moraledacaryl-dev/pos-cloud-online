"""Verify the owner-only preview through the actual isolated launcher and browser."""

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
data = Path(tempfile.gettempdir()) / ("pos-breakfast-preview-" + secrets.token_hex(4)) / "pos-training"
env = {**os.environ, "POS_TRAINING_BREAKFAST_PREVIEW": "1", "TRAINING_PREVIEW_KEY_FILE": str(data / "trainer-key"),
       "PLAYWRIGHT_HTML_OUTPUT_DIR": "training-preview-report"}
child = subprocess.Popen([sys.executable, str(ROOT / "scripts/start-pos-training.py"), "--no-window", "--data", str(data)],
                         cwd=ROOT, env=env)
try:
    for _ in range(160):
        if child.poll() is not None:
            raise RuntimeError("Owner preview launcher exited.")
        try:
            with urlopen("http://127.0.0.1:3430/api/training/catalogue", timeout=1) as response:
                course = json.load(response)
            assert course["environment"] == "isolated-training" and course["breakfast_owner_preview"] is True
            assert len(course["lessons"]) == 47
            break
        except OSError:
            time.sleep(0.3)
    else:
        raise RuntimeError("Owner preview did not become ready.")
    subprocess.run([shutil.which("node"), str(ROOT / "frontend/node_modules/@playwright/test/cli.js"), "test",
                    "--config", "playwright.training.config.mjs", "--output", "training-preview-test-results", "breakfast-preview.spec.mjs"], cwd=ROOT / "frontend",
                   env=env, check=True)
finally:
    if child.poll() is None:
        child.terminate()
        child.wait(timeout=25)
