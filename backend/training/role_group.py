"""Role restrictions apply only to a local training media package."""
import json
import os
from pathlib import Path

GROUPS = {"staff": {"cashier", "kitchen", "cafe"}, "manager": {"manager"}}


def role_group(root: Path):
    marker = root / "approved-media" / "role-package.json"
    requested = os.environ.get("HO_TRAINING_ROLE_GROUP")
    if marker.parent.is_symlink() or marker.is_symlink():
        return "blocked"
    if not marker.exists():
        return "blocked" if requested else None
    try:
        value = json.loads(marker.read_text(encoding="utf-8"))
        group = value["group"]
        if value != {"group": group} or group not in GROUPS or (requested and requested != group):
            return "blocked"
        return group
    except (OSError, ValueError, KeyError, TypeError):
        return "blocked"


def allowed_roles(root: Path, all_roles):
    group = role_group(root)
    return set(all_roles) if group is None else GROUPS.get(group, set())
