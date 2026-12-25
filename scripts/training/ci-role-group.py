"""Check the real native role package catalogue and enrollment boundary."""
import argparse
import http.cookiejar
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen

parser = argparse.ArgumentParser()
parser.add_argument("--executable", required=True, type=Path)
args = parser.parse_args()
exe = args.executable.resolve()
with tempfile.TemporaryDirectory(prefix="role-native-proof-") as temp:
    for group, allowed in (("staff", {"cashier","kitchen","cafe"}), ("manager", {"manager"})):
        root = Path(temp) / group / "pos-training"
        root.mkdir(parents=True)
        # Same local safety marker as the existing initializer uses; player
        # generates private session keys and fictional records at first boot.
        (root / "training-only.json").write_text(json.dumps({"application":"hidden-oasis-pos-training","schema":1}))
        (root / "approved-media").mkdir()
        (root / "approved-media/role-package.json").write_text(json.dumps({"group":group}))
        env = dict(os.environ, HO_TRAINING_ROLE_GROUP=group)
        env.pop("POS_TRAINING_BREAKFAST_PREVIEW",None)
        child = subprocess.Popen([str(exe),"--no-window","--data",str(root)],env=env)
        try:
            for _ in range(150):
                try:
                    with urlopen("http://127.0.0.1:3430/api/training/catalogue",timeout=1) as response:
                        catalogue=json.load(response)
                    break
                except OSError:
                    time.sleep(.5)
            else:
                raise RuntimeError("Native role package did not start")
            assert set(catalogue["roles"])==allowed
            assert not catalogue["breakfast_owner_preview"]
            assert all(set(row["roles"])<=allowed for row in catalogue["lessons"])
            opener=build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))
            def enrol(role, opener=opener):
                req=Request("http://127.0.0.1:3430/api/training/enrol",data=json.dumps({"name":"Sample "+role,"role":role,"pin":"Practice-123"}).encode(),headers={"X-Requested-With":"HiddenOasisPOSTraining","Origin":"http://127.0.0.1:3430","Content-Type":"application/json"})
                try:
                    with opener.open(req,timeout=15) as response:return response.status
                except HTTPError as exc:return exc.code
            assert enrol("manager" if group=="staff" else "cashier")==422
            assert enrol(next(iter(allowed)))==200
            print(group, "native role package catalogue, allow/deny enrollment, breakfast closed: PASS")
        finally:
            if os.name=="nt":
                subprocess.run(["taskkill","/PID",str(child.pid),"/T","/F"], check=True)
            else:
                child.terminate()
            child.wait(timeout=30)
        time.sleep(1)
