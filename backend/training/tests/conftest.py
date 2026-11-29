import os

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def training(tmp_path, monkeypatch):
    for key in list(os.environ):
        if (
            key in {"DATABASE_URL", "SECRET_KEY", "NEXT_PUBLIC_API_BASE", "ACCOUNTING_API_BASE", "REDIS_URL", "ENVIRONMENT"}
            or "INTEGRATION" in key
            or key.startswith(("PGHOST", "PGDATABASE", "PGUSER", "PGPASSWORD"))
        ):
            monkeypatch.delenv(key, raising=False)
    from training.main import create_app

    app = create_app(tmp_path / "pos-training", guard_network=False)
    client = TestClient(app, headers={"X-Requested-With": "HiddenOasisPOSTraining", "Origin": "http://127.0.0.1:3430"})
    return app, client, tmp_path / "pos-training"
