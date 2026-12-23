"""Local, owner-reviewed training media only. No external URLs or live data."""
import hashlib
import json
import re
from pathlib import Path

FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,95}\.mp4$")
HASH = re.compile(r"^[a-f0-9]{64}$")


class MediaCatalogue:
    def __init__(self, root: Path, lessons):
        self.directory = root / "approved-media"
        self.lessons = lessons

    def entries(self):
        path = self.directory / "manifest.json"
        if self.directory.is_symlink() or path.is_symlink() or not path.is_file():
            return {}
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(entries, dict):
                return {}
            result = {}
            for lesson_id, entry in entries.items():
                if lesson_id not in self.lessons or not isinstance(entry, dict) or entry.get("approved") is not True:
                    continue
                name, revision = entry.get("file"), entry.get("sha256")
                if not isinstance(name, str) or not FILE.fullmatch(name) or not isinstance(revision, str) or not HASH.fullmatch(revision):
                    continue
                media = self.directory / name
                if media.is_symlink() or not media.is_file() or media.stat().st_size == 0:
                    continue
                # This is deliberately an explicit local review manifest. Check bytes,
                # not merely file names, so replacing an approved clip invalidates it.
                with media.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != revision:
                        continue
                result[lesson_id] = {"revision": revision, "path": media}
            return result
        except (OSError, ValueError, TypeError):
            return {}
