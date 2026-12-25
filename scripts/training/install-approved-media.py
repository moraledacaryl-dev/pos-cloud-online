"""Offline role-media installer. No keys, real profile, or data in this bundle."""
import hashlib
import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile

# App-specific immutable manifest and launcher location are added when built.
APP = 'POS'
EXPECTED = {'staff': {'graded': {'cashier:open-shift': {'file': 'HO-02-POS-06.mp4', 'sha256': 'c424f5b42124d3feeffa7658892385b416b705905fb52e2a7447b0d2a0c235f8', 'approved': True}, 'cashier:cash-change': {'file': 'HO-03-POS-01.mp4', 'sha256': 'b53ead347b0fa731764051c9656e6dd2fa468a5155d2ec6fbc8bb3c1bf18766d', 'approved': True}, 'cashier:edit-order': {'file': 'HO-05-POS-09.mp4', 'sha256': '0b6f643cf16212a4dd70079fe80796677ec9d0e2e3053f5b05941a7ca43ae9de', 'approved': True}, 'cashier:paid-in': {'file': 'HO-06-POS-15.mp4', 'sha256': 'a6d8c470de6cfa1096f9fbe46841f8fff48802ce8ef01d7ff2801dd8ad30bc48', 'approved': True}, 'cashier:offline': {'file': 'HO-07-POS-18.mp4', 'sha256': 'b34306c78793ff6ca1e77f65807da72bb596c93d0d3100a9869e533b34387f85', 'approved': True}, 'cashier:uncertain-payment': {'file': 'HO-08-POS-19.mp4', 'sha256': '9af8cd452ffb561d9d69f4b4648df24c467a08d2f7268efd05ab27629db6c465', 'approved': True}, 'cashier:takeout': {'file': 'HO-09-POS-24.mp4', 'sha256': '861589b68e3d6961f0192024c785bd61f64baa31d3d4e09eef6c09295c7c865c', 'approved': True}, 'kitchen:acknowledge': {'file': 'HO-10-POS-02.mp4', 'sha256': 'be0ec8505d6d17f428f8b6c276369e67a1278c7a67610cc6a5cf4bcc4a66ecfb', 'approved': True}, 'kitchen:partial-ready': {'file': 'HO-11-POS-11.mp4', 'sha256': '659ffd0aeaee2bbec4efcad2b6f2b4ccf46557ffd3417baa1463104a6e2043d1', 'approved': True}, 'cafe:acknowledge': {'file': 'HO-14-POS-14.mp4', 'sha256': 'c6e23db6fabe1ea6d34aede4d161f4e3f996d654893fabd0f58b955e9bfd1332', 'approved': True}, 'kitchen:serve': {'file': 'HO-74-POS-KITCHEN-RECALL.mp4', 'sha256': '892b49a0cbdbc8686bad26f546f282ce977023d547e08addba92da0fec82bbed', 'approved': True}, 'cafe:serve': {'file': 'HO-74-POS-KITCHEN-RECALL.mp4', 'sha256': '892b49a0cbdbc8686bad26f546f282ce977023d547e08addba92da0fec82bbed', 'approved': True}, 'cashier:room-charge': {'file': 'HO-76-POS-BOOK-CASHIER.mp4', 'sha256': '5b0187bc6014075cb63ebc199b0447e0d62300ad6cd13d389c606aa5de7adb23', 'approved': True}}, 'companion': {'ref-pos-25': {'approved': True, 'file': 'HO-01-POS-25.mp4', 'sha256': 'f49447c3b8aafff3f8a347036c9ed11148b8181c21948900c5b7e1e18e4cefb0'}, 'ref-pos-08': {'approved': True, 'file': 'HO-04-POS-08.mp4', 'sha256': '0fd8afe6507b16946d42007abeb1409164f9af98d62dbaa40b77e6e27e01e5a5'}, 'ref-pos-13': {'approved': True, 'file': 'HO-12-POS-13.mp4', 'sha256': '64f46cd885e27d4bdb2c9dbada63972386a9a84fcb6ca75625a57f8550e531ce'}, 'ref-pos-03': {'approved': True, 'file': 'HO-13-POS-03.mp4', 'sha256': '90272cc37991416c909951623cecfa376b2266b110499b51a6f1458be8e18441'}}}, 'manager': {'graded': {'manager:uncertain-payment': {'file': 'HO-15-POS-04.mp4', 'sha256': '952c69ab4705d79d23343258609b6b55ab8fe7b1c062f08d51f9880afda66ad6', 'approved': True}, 'manager:close': {'file': 'HO-16-POS-05.mp4', 'sha256': 'e7a7a384da4ece990612c17b0fc7c94bccaa82c50c3978e534b9d8c07ef90c38', 'approved': True}, 'manager:split-payment': {'file': 'HO-17-POS-07.mp4', 'sha256': 'd7aae94535ce12d93ba5cde5eea4440624a90aaf1ae6f569189348162f41dc2c', 'approved': True}, 'manager:void': {'file': 'HO-18-POS-10.mp4', 'sha256': '07a58d5c2dde90f6b1fc61bc8c321daf6382521f9ef847a3bdbac401f081f2b4', 'approved': True}, 'manager:partial-refund': {'file': 'HO-19-POS-12.mp4', 'sha256': 'aa9f996d28708be2e72e3bf33a9805d455236fcc446ac9b0d9f42a41391337db', 'approved': True}, 'manager:paid-out': {'file': 'HO-20-POS-16.mp4', 'sha256': 'f7c990a6049b3e99f1f70f4ea04c527288d16634fb5e7412e818c3afcc0ce49a', 'approved': True}, 'manager:discount': {'file': 'HO-21-POS-17.mp4', 'sha256': '5a1948684262e932c1883e3f1029c5714e9a096afda009965fb44082934e77dc', 'approved': True}, 'manager:availability': {'file': 'HO-22-POS-20.mp4', 'sha256': 'e106551863ddabbba27ef6332a7e82d9fde461f63cc4c26a8388f75856805113', 'approved': True}, 'manager:sync-review': {'file': 'HO-23-POS-21.mp4', 'sha256': '497b684c10890a4cdbf37c4b21fde4bb36992fa83f92faacc90101831199b1a4', 'approved': True}, 'manager:handover': {'file': 'HO-24-POS-22.mp4', 'sha256': 'c66c3ea7daeac1a43e13111370d71e7b7e82b05980c5e1d3bb1d9d505a99a7cb', 'approved': True}, 'manager:transfer-table': {'file': 'HO-25-POS-23.mp4', 'sha256': '0509cfb98e908983bec6769580eb09e185562e68f19ad9d18485978e232e11d6', 'approved': True}, 'manager:reopen': {'file': 'HO-26-POS-26.mp4', 'sha256': '3a10acc6603e601c8bda4723f552c6337ada89c080fc834893a7bb210d5decc5', 'approved': True}, 'manager:daily-indicators': {'file': 'HO-78-POS-daily-indicators.mp4', 'sha256': '3f66c7c312a274939d0c977743416dfe3394f3cb6481e65ac9c0dd9594be17e2', 'approved': True}}, 'companion': {'ref-pos-book-verify': {'approved': True, 'file': 'HO-75-POS-BOOK-VERIFY.mp4', 'sha256': '92b53c53fcbceba0f6954631b395b1e2800603f16c1759c9e2f28e79b1eaf60b'}}}}
LAUNCHER = 'Hidden Oasis POS Training/Hidden Oasis POS Training.exe'


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def linked(path):
    if not path.exists() and not path.is_symlink():
        return False
    attrs = getattr(path.lstat(), "st_file_attributes", 0)
    return path.is_symlink() or bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def verify_regular(path):
    if linked(path) or not path.is_file():
        raise ValueError("Missing or unsafe file: " + path.name)


def read_json(path):
    verify_regular(path)
    return json.loads(path.read_text(encoding="utf-8"))


def write_atomic(path, value):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        json.dump(value, stream, indent=2)
        temp = pathlib.Path(stream.name)
    try:
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def install(bundle, state, expected):
    if linked(bundle) or linked(state) or not bundle.is_dir():
        raise ValueError("Use regular training folders, not shortcuts.")
    group = read_json(bundle / "role-package.json")["group"]
    if group not in expected:
        raise ValueError("Unknown media role package.")
    wanted = expected[group]
    graded, extra = wanted["graded"], wanted["companion"]
    supplied = read_json(bundle / "manifest.json")
    refs = read_json(bundle / "companion-manifest.json")
    if supplied != graded or refs != {"group": group, "entries": extra}:
        raise ValueError("Wrong or changed role manifest.")
    all_entries = list(graded.values()) + list(extra.values())
    for entry in all_entries:
        f = bundle / entry["file"]
        verify_regular(f)
        if sha(f) != entry["sha256"]:
            raise ValueError("Changed video: " + f.name)

    folder = state / "approved-media"
    if linked(folder):
        raise ValueError("The existing local media folder is a shortcut.")
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / "role-package.json"
    if marker.exists() and read_json(marker) != {"group": group}:
        raise ValueError("Different role media already installed. Ask the supervisor; existing work is unchanged.")
    gm = folder / "manifest.json"
    cm = folder / "companion-manifest.json"
    prior = read_json(gm) if gm.exists() else {}
    oldrefs = read_json(cm) if cm.exists() else {"group": group, "entries": {}}
    if not isinstance(prior, dict) or oldrefs.get("group") != group or not isinstance(oldrefs.get("entries"), dict):
        raise ValueError("Existing media manifest is not safe to merge.")
    previous_extra = oldrefs["entries"]
    # Never overwrite older approved bytes or enable a different role. Pending
    # entries are preserved, but unmatched approved entries require trainer review.
    for old, new in [(prior, graded), (previous_extra, extra)]:
        for key, entry in old.items():
            if isinstance(entry, dict) and entry.get("approved") is True and new.get(key) != entry:
                raise ValueError("Existing approved media differs. Ask the supervisor. No records removed.")
    for entry in all_entries:
        target = folder / entry["file"]
        if linked(target) or (target.exists() and (not target.is_file() or sha(target) != entry["sha256"])):
            raise ValueError("Existing media file differs: " + target.name)
    # All checks above succeed before copying; copies are additive and individual
    # files/manifests replace atomically. A cancelled copy can be retried safely.
    for entry in all_entries:
        target = folder / entry["file"]
        if not target.exists():
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
                stage = pathlib.Path(stream.name)
            try:
                shutil.copyfile(bundle / entry["file"], stage)
                if sha(stage) != entry["sha256"]:
                    raise ValueError("Video changed during copy.")
                os.replace(stage, target)
            finally:
                if stage.exists():
                    stage.unlink()
    write_atomic(gm, {**prior, **graded})
    write_atomic(cm, {"group": group, "entries": {**previous_extra, **extra}})
    write_atomic(marker, {"group": group})
    return len({entry["file"] for entry in all_entries})


def self_test():
    with tempfile.TemporaryDirectory() as temp:
        base = pathlib.Path(temp)
        bundle, state = base / "bundle", base / "isolated-state"
        bundle.mkdir()
        state.mkdir()
        history = state / "DO-NOT-CHANGE.txt"
        history.write_text("fictional prior profile", encoding="utf-8")
        content = b"non-media integrity fixture; no real user data"
        clip = bundle / "fixture.mp4"
        clip.write_bytes(content)
        entry = {"approved": True, "file": clip.name, "sha256": hashlib.sha256(content).hexdigest()}
        rows = {"cashier:safe-lesson": entry}
        refs = {"ref-sample": entry}
        expected = {"staff": {"graded": rows, "companion": refs}, "manager": {"graded": {}, "companion": {}}}
        write_atomic(bundle / "role-package.json", {"group": "staff"})
        write_atomic(bundle / "manifest.json", rows)
        write_atomic(bundle / "companion-manifest.json", {"group": "staff", "entries": refs})
        assert install(bundle, state, expected) == 1
        assert install(bundle, state, expected) == 1
        assert history.read_text(encoding="utf-8") == "fictional prior profile"
        clip.write_bytes(b"tampered")
        try:
            install(bundle, state, expected)
            raise AssertionError("Tampered fixture accepted")
        except ValueError:
            pass
        clip.write_bytes(content)
        write_atomic(bundle / "role-package.json", {"group": "manager"})
        write_atomic(bundle / "manifest.json", {})
        write_atomic(bundle / "companion-manifest.json", {"group": "manager", "entries": {}})
        try:
            install(bundle, state, expected)
            raise AssertionError("Cross-role install accepted")
        except ValueError:
            pass
        assert history.read_text(encoding="utf-8") == "fictional prior profile"
        print("PASS: offline role-media install, repeat, hash denial, cross-role denial, history preservation")


def main():
    if sys.argv[1:] == ["--self-test"]:
        self_test()
        return
    if sys.platform != "win32":
        raise RuntimeError("This package is for Windows only.")
    base = pathlib.Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
    launcher = base / LAUNCHER
    verify_regular(launcher)
    bundle = base / "training-media"
    local = pathlib.Path(os.environ["LOCALAPPDATA"]) / "HiddenOasis"
    state = local / ("pos-training" if APP == "POS" else "OperationsTraining")
    if APP == "POS":
        # Preserve the existing product's isolated-state initializer and keys.
        from training.safety import configure
        original = dict(os.environ)
        try:
            configure(state)
        finally:
            os.environ.clear()
            os.environ.update(original)
    else:
        if linked(state):
            raise ValueError("The local Operations practice folder is a shortcut.")
        state.mkdir(parents=True, exist_ok=True)
    count = install(bundle, state, EXPECTED)
    print("Ready: " + str(count) + " verified training videos.")
    env = dict(os.environ, HO_TRAINING_ROLE_GROUP=read_json(bundle / "role-package.json")["group"])
    env.pop("POS_TRAINING_BREAKFAST_PREVIEW", None)
    subprocess.Popen([str(launcher)], cwd=launcher.parent, env=env)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("Training did not open. " + str(exc), file=sys.stderr)
        if sys.argv[1:] != ["--self-test"] and sys.platform == "win32":
            input("Press Enter and ask your supervisor.")
        raise SystemExit(1) from exc
