"""Establish isolation before importing the POS database or routers."""

import json
import os
import secrets
import sys
from pathlib import Path

MARKER = {"application": "hidden-oasis-pos-training", "schema": 1}


def configure(root: Path):
    if root.is_symlink() or any(p.is_symlink() for p in root.absolute().parents):
        raise RuntimeError("Use a regular training data folder.")
    root = root.expanduser().absolute()
    if root.name != "pos-training":
        raise RuntimeError("Use a dedicated pos-training data directory.")
    forbidden = [
        k
        for k, v in os.environ.items()
        if v
        and (
            k in {"DATABASE_URL", "SECRET_KEY", "NEXT_PUBLIC_API_BASE", "ACCOUNTING_API_BASE", "REDIS_URL"}
            or k.startswith(("ACCOUNTING_", "INVENTORY_", "OPERATIONS_", "STAFF_", "ACCESS_TOKEN_", "REFRESH_TOKEN_"))
            or "INTEGRATION" in k
            or k.startswith(("PGHOST", "PGDATABASE", "PGUSER", "PGPASSWORD"))
            or k == "POS_KDS_STATION_SCOPE_JSON"
            or (k == "POS_KDS_STATION_SCOPE_ENABLED" and v != "false")
        )
    ]
    if forbidden or os.environ.get("ENVIRONMENT", "training") not in {"training", "test"}:
        raise RuntimeError("Open the separate POS Training application without live connection settings.")
    for folder in (Path.cwd(), Path(__file__).resolve().parents[1]):
        if any(folder.glob(".env")) or any(folder.glob(".env.local")):
            raise RuntimeError("POS Training must run separately from a live installation.")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    marker = root / "training-only.json"
    if marker.exists():
        if marker.is_symlink() or json.loads(marker.read_text()) != MARKER:
            raise RuntimeError("The practice folder could not be verified. Ask your trainer for help.")
    elif any(root.iterdir()):
        raise RuntimeError("This folder already contains files. Existing work was kept.")
    else:
        marker.write_text(json.dumps(MARKER))
    if os.name == "posix":
        root.chmod(0o700)
    for name in ("session-key", "trainer-key"):
        path = root / name
        if path.is_symlink():
            raise RuntimeError("Training keys cannot be links.")
        if not path.exists():
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as stream:
                stream.write(secrets.token_urlsafe(48))
    os.environ.update(
        ENVIRONMENT="test",
        DATABASE_URL="sqlite:///:memory:",
        SECRET_KEY=(root / "session-key").read_text(),
        STARTUP_REQUIRE_MIGRATIONS="false",
        RATE_LIMIT_ENABLED="false",
        RATE_LIMIT_BACKEND="memory",
        ACCOUNTING_API_BASE="http://127.0.0.1:1/disabled",
        REDIS_URL="redis://127.0.0.1:1/0",
        INVENTORY_INTEGRATION_ENABLED="false",
        OPERATIONS_INTEGRATION_ENABLED="false",
        STAFF_INTEGRATION_ENABLED="false",
        CORS_ORIGINS="http://127.0.0.1:3430",
    )
    return root


def deny_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto"}:
        raise PermissionError("POS Training cannot contact another application.")


def install_network_guard():
    sys.addaudithook(deny_network)
