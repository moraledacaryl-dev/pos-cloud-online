import os
import subprocess
import sys
from pathlib import Path

import pytest

from training.safety import configure


@pytest.mark.parametrize(
    "key",
    [
        "DATABASE_URL",
        "ACCOUNTING_API_TOKEN",
        "ACCOUNTING_API_BASE",
        "INVENTORY_API_BASE",
        "INTEGRATION_API_KEY",
        "SECRET_KEY",
        "PGPASSWORD",
        "POS_KDS_STATION_SCOPE_JSON",
        "POS_KDS_STATION_SCOPE_ENABLED",
    ],
)
def test_live_settings_are_refused_before_creating_data(tmp_path, monkeypatch, key):
    for candidate in list(os.environ):
        if (
            candidate in {"DATABASE_URL", "SECRET_KEY", "ENVIRONMENT", "REDIS_URL"}
            or candidate.startswith(("ACCOUNTING_", "INVENTORY_", "PG", "OPERATIONS_", "STAFF_"))
            or "INTEGRATION" in candidate
        ):
            monkeypatch.delenv(candidate, raising=False)
    monkeypatch.setenv(key, "not-a-training-setting")
    data = tmp_path / "pos-training"
    with pytest.raises(RuntimeError):
        configure(data)
    assert not data.exists()


def test_existing_unknown_data_is_never_reset(tmp_path, monkeypatch):
    for key in list(os.environ):
        if (
            key in {"DATABASE_URL", "SECRET_KEY", "ENVIRONMENT", "REDIS_URL"}
            or key.startswith(("ACCOUNTING_", "INVENTORY_", "PG", "OPERATIONS_", "STAFF_"))
            or "INTEGRATION" in key
        ):
            monkeypatch.delenv(key, raising=False)
    data = tmp_path / "pos-training"
    data.mkdir()
    sentinel = data / "previous-work.txt"
    sentinel.write_text("Keep this file")
    with pytest.raises(RuntimeError):
        configure(data)
    assert sentinel.read_text() == "Keep this file"


def test_runtime_denies_outbound_connections_and_dns():
    root = Path(__file__).resolve().parents[2]
    code = "from training.safety import install_network_guard; import socket; install_network_guard(); denied=0\nfor target in ('dns','connect'):\n try:\n  socket.getaddrinfo('example.com',443) if target=='dns' else socket.socket().connect(('127.0.0.1',9))\n except PermissionError: denied+=1\nassert denied==2"
    result = subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": str(root)}, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
