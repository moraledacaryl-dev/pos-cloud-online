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

    def entries(self, role, only_lesson=None):
        path = self.directory / "manifest.json"
        if self.directory.is_symlink() or path.is_symlink() or not path.is_file():
            return {}
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(entries, dict):
                return {}
            result = {}
            checked = {}
            # A per-duty entry overrides a shared entry, including a pending or
            # invalid approval. This prevents an unpublished cafe-specific clip
            # from falling back to a kitchen/shared clip accidentally.
            for lesson_id, lesson in self.lessons.items():
                if (only_lesson is not None and lesson_id != only_lesson) or role not in lesson["roles"]:
                    continue
                variant = f"{role}:{lesson_id}"
                entry = entries[variant] if variant in entries else entries.get(lesson_id)
                if not isinstance(entry, dict) or entry.get("approved") is not True:
                    continue
                name, revision = entry.get("file"), entry.get("sha256")
                if not isinstance(name, str) or not FILE.fullmatch(name) or not isinstance(revision, str) or not HASH.fullmatch(revision):
                    continue
                media = self.directory / name
                if media.is_symlink() or not media.is_file() or media.stat().st_size == 0:
                    continue
                # This is deliberately an explicit local review manifest. Check bytes,
                # not merely file names, so replacing an approved clip invalidates it.
                if media not in checked:
                    with media.open("rb") as stream:
                        checked[media] = hashlib.file_digest(stream, "sha256").hexdigest()
                if checked[media] != revision:
                    continue
                result[lesson_id] = {"revision": revision, "path": media}
            return result
        except (OSError, ValueError, TypeError):
            return {}

    def approval_declared_or_invalid(self, role, lesson_id):
        """Distinguish intentionally pending media from an unusable approval.

        The explicit owner test bypass must not turn a corrupted or missing
        approved clip into a no-video lesson. A malformed manifest fails closed.
        """
        path = self.directory / "manifest.json"
        if self.directory.is_symlink() or path.is_symlink():
            return True
        if not path.exists():
            return False
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(entries, dict):
                return True
            variant = f"{role}:{lesson_id}"
            entry = entries[variant] if variant in entries else entries.get(lesson_id)
            if entry is None:
                return False
            return not isinstance(entry, dict) or entry.get("approved") is not False
        except (OSError, ValueError, TypeError):
            return True
