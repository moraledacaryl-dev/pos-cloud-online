"""Approved companion clips: separate from course IDs and assessments."""
import hashlib
import json
from pathlib import Path

REFERENCE = {'ref-pos-25': {'title': 'Set a personal password', 'roles': ['cashier', 'kitchen', 'cafe'], 'group': 'staff', 'file': 'HO-01-POS-25.mp4', 'sha256': 'f49447c3b8aafff3f8a347036c9ed11148b8181c21948900c5b7e1e18e4cefb0', 'note': 'Use your own named account. Do not use a real password in practice.'}, 'ref-pos-08': {'title': 'Check a room charge', 'roles': ['cashier'], 'group': 'staff', 'file': 'HO-04-POS-08.mp4', 'sha256': '0fd8afe6507b16946d42007abeb1409164f9af98d62dbaa40b77e6e27e01e5a5', 'note': 'Select an existing verified guest only. If no booking matches, stop; ask Reception or your supervisor to verify it. Pending room charge is not payment.'}, 'ref-pos-13': {'title': 'Release a held course', 'roles': ['kitchen'], 'group': 'staff', 'file': 'HO-12-POS-13.mp4', 'sha256': '64f46cd885e27d4bdb2c9dbada63972386a9a84fcb6ca75625a57f8550e531ce', 'note': 'Extra video for your assigned role. Watching does not count as a passed lesson.'}, 'ref-pos-03': {'title': 'Cafe sales and drink tickets', 'roles': ['cafe'], 'group': 'staff', 'file': 'HO-13-POS-03.mp4', 'sha256': '90272cc37991416c909951623cecfa376b2266b110499b51a6f1458be8e18441', 'note': 'Extra video for your assigned role. Watching does not count as a passed lesson.'}, 'ref-pos-book-verify': {'title': 'Verify a booking', 'roles': ['manager'], 'group': 'manager', 'file': 'HO-75-POS-BOOK-VERIFY.mp4', 'sha256': '92b53c53fcbceba0f6954631b395b1e2800603f16c1759c9e2f28e79b1eaf60b', 'note': 'For a supervisor with the assigned booking verification permission only. Cashiers must not add or edit booking details.'}}

def approved_companions(root: Path, role: str):
    folder = root / "approved-media"
    manifest = folder / "companion-manifest.json"
    try:
        if folder.is_symlink() or manifest.is_symlink() or not manifest.is_file():
            return {}
        value = json.loads(manifest.read_text(encoding="utf-8"))
        group = value.get("group")
        entries = value.get("entries")
        if group not in ("staff", "manager") or not isinstance(entries, dict):
            return {}
        output = {}
        for key, spec in REFERENCE.items():
            if spec["group"] != group or role not in spec["roles"]:
                continue
            expected = {"approved": True, "file": spec["file"], "sha256": spec["sha256"]}
            entry = entries.get(key)
            if not isinstance(entry, dict) or entry != expected or entry["approved"] is not True:
                continue
            path = folder / spec["file"]
            if path.is_symlink() or not path.is_file():
                continue
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != spec["sha256"]:
                    continue
            output[key] = {**spec, "path": path}
        return output
    except (OSError, ValueError, TypeError, AttributeError):
        return {}
