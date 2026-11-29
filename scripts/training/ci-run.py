"""Exercise the complete source or native app and verify a cold restart."""

import argparse
import http.cookiejar
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen

ROOT = Path(__file__).resolve().parents[2]
parser = argparse.ArgumentParser()
parser.add_argument("--executable", type=Path)
args = parser.parse_args()
work = Path(os.environ.get("RUNNER_TEMP", tempfile.gettempdir())) / (
    "pos-native-proof-" + secrets.token_hex(4)
)
work.mkdir(parents=True)
data = work / "pos-training"
command = (
    [str(args.executable.resolve())]
    if args.executable
    else [sys.executable, str(ROOT / "scripts/start-pos-training.py")]
)
command += ["--no-window", "--data", str(data)]
log = open(work / "launcher.log", "w", encoding="utf-8")  # noqa: SIM115 - closed after child cleanup
child = None


def start():
    process = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=log)
    for _ in range(180):
        if process.poll() is not None:
            error = data / "launcher-error.log"
            if error.exists():
                print(error.read_text())
            raise RuntimeError("The complete training launcher stopped.")
        try:
            with urlopen(
                "http://127.0.0.1:3430/api/training/catalogue", timeout=1
            ) as response:
                course = json.load(response)
            assert (
                course["environment"] == "isolated-training"
                and len(course["lessons"]) == 44
            )
            return process
        except OSError:
            time.sleep(0.3)
    raise RuntimeError("Training did not become ready.")


def stop(process):
    if process and process.poll() is None:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"], check=True
            )
        else:
            process.terminate()
        process.wait(timeout=25)


def client():
    return build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))


def request(opener, path, payload=None, attempt=""):
    headers = {
        "Content-Type": "application/json",
        "X-Requested-With": "HiddenOasisPOSTraining",
        "Origin": "http://127.0.0.1:3430",
        "X-POS-Training-Attempt": attempt,
    }
    call = Request(
        "http://127.0.0.1:3430/api/training" + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers=headers,
    )
    with opener.open(call, timeout=20) as response:
        return json.load(response)


try:
    child = start()
    subprocess.run(
        [
            shutil.which("node"),
            str(ROOT / "frontend/node_modules/@playwright/test/cli.js"),
            "test",
            "--config",
            "playwright.training.config.mjs",
        ],
        cwd=ROOT / "frontend",
        check=True,
    )
    browser = client()
    name = "Recovery " + secrets.token_hex(4)
    passcode = secrets.token_urlsafe(16)
    learner = request(
        browser, "/enrol", {"name": name, "role": "cashier", "pin": passcode}
    )
    attempt = request(browser, "/start", {"lesson": "paid-in", "mode": "guided"})
    request(
        browser,
        "/draft",
        {"note": "Keep my unfinished handover.", "answer": "", "step": 1},
        attempt["id"],
    )
    request(
        browser,
        "/workspace",
        {"route": "/cash-movements", "state": {"form": {"amount": "35.50"}}},
        attempt["id"],
    )
    before = request(browser, "/me")
    keys = [(data / name).read_bytes() for name in ("session-key", "trainer-key")]
    stop(child)
    child = start()
    fresh = client()
    request(fresh, "/sign-in", {"name": name, "pin": passcode})
    after = request(fresh, "/me")
    assert before["learner"]["id"] == after["learner"]["id"] == learner["id"]
    assert (
        after["attempt"]["id"] == attempt["id"]
        and after["attempt"]["note"] == "Keep my unfinished handover."
        and after["attempt"]["step"] == 1
    )
    saved = request(fresh, "/workspace?route=%2Fcash-movements", attempt=attempt["id"])
    assert saved["state"]["form"]["amount"] == "35.50"
    assert keys == [
        (data / name).read_bytes() for name in ("session-key", "trainer-key")
    ]
    proof = {
        "full_app_started": True,
        "employee_browser_checks": "passed",
        "fresh_login_after_restart": True,
        "learner_preserved": True,
        "attempt_preserved": True,
        "notes_preserved": True,
        "workspace_preserved": True,
        "private_keys_preserved": True,
        "live_transactions_created": False,
    }
    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    (output / "TRAINING-VERIFICATION.json").write_text(
        json.dumps(proof, indent=2) + "\n"
    )
except BaseException:
    log.flush()
    for output in [work / "launcher.log", data / "launcher-error.log", *sorted((data / "logs").glob("*.log"))]:
        if output.exists():
            print(str(output) + "\n" + output.read_text(encoding="utf-8", errors="replace")[-16000:])
    raise
finally:
    stop(child)
    log.close()
