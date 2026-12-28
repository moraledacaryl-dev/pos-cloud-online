import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import api_router, my_work
from app.api.deps import get_current_user
from app.db.database import Base, get_db
from app.models.entities import CashMovement, PosOrder, PosOrderPayment, RegisterSession, SyncOutboxEvent, User
from app.models.staff_identity import PosUserStaffLink, StaffIdentity


@pytest.fixture
def workspace():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        user = SimpleNamespace(id=81, session_version=7, role="staff", is_active=True, must_change_password=False)
        app = FastAPI()
        app.include_router(api_router, prefix="/api")
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[get_db] = lambda: db
        with TestClient(app, headers={"X-POS-Operator": "81.7"}) as client:
            yield client, user, db
    engine.dispose()


def test_default_off_and_named_link_controls(workspace, monkeypatch):
    client, user, db = workspace
    monkeypatch.delenv("POS_RECEPTION_BREAKFAST_ENABLED", raising=False)
    monkeypatch.delenv("POS_AFTER_HOURS_ENABLED", raising=False)
    response = client.get("/api/my-work")
    assert response.json() == {"tasks": []}
    assert "no-store" in response.headers["cache-control"]
    monkeypatch.setenv("POS_RECEPTION_BREAKFAST_ENABLED", "true")
    monkeypatch.setenv("POS_RECEPTION_BREAKFAST_USER_IDS", json.dumps([user.id]))
    monkeypatch.setenv("POS_RECEPTION_BREAKFAST_REGISTER_ID", "11")
    monkeypatch.setenv("POS_BREAKFAST_PRESELECTION_ENABLED", "true")
    monkeypatch.setenv("POS_BREAKFAST_DRINK_STATION", "cafe")
    assert client.get("/api/my-work").json() == {"tasks": []}
    employee = User(id=user.id, username="fixture-entry", role="staff", hashed_password="fixture-only", is_active=True)
    identity = StaffIdentity(source_staff_id=54, employee_code="WORK-54", display_name="Fixture", is_active=True)
    db.add_all([employee, identity])
    db.flush()
    db.add(PosUserStaffLink(user_id=user.id, staff_identity_id=identity.id))
    db.commit()
    assert client.get("/api/my-work").json() == {"tasks": [{"key": "breakfast", "status": "check_shift"}]}
    identity.is_active = False
    db.commit()
    assert client.get("/api/my-work").json() == {"tasks": []}
    for table in (PosOrder, PosOrderPayment, RegisterSession, CashMovement, SyncOutboxEvent):
        assert db.query(table).count() == 0


def test_task_isolation_and_minimal_projection(workspace, monkeypatch):
    client, user, _ = workspace
    def held(db, actor):
        raise HTTPException(503, "Fixture internal details")

    monkeypatch.setattr(my_work.reception_breakfast, "scope", held)
    monkeypatch.setattr(my_work.after_hours, "sale_scope", lambda db, actor: object())
    assert client.get("/api/my-work").json() == {"tasks": [
        {"key": "breakfast", "status": "unavailable"}, {"key": "sales", "status": "ready"}]}
    user.role = "owner"
    assert client.get("/api/my-work").json() == {"tasks": []}
    user.role = "staff"
    user.must_change_password = True
    assert client.get("/api/my-work").json() == {"tasks": []}


def test_tab_from_previous_operator_or_session_stops_before_business_action(workspace):
    client, user, db = workspace
    user.id = 82
    assert client.get("/api/my-work").status_code == 409
    assert client.get("/api/reception-breakfast/plans").status_code == 409
    assert client.post("/api/reception-breakfast/send", json={}).status_code == 409
    assert client.post("/api/after-hours/orders", json={}).status_code == 409
    assert client.post("/api/after-hours/orders/5/pay", json={}).status_code == 409
    user.id = 81
    user.session_version += 1
    assert client.get("/api/after-hours/menu").status_code == 409
    assert client.get("/api/my-work", headers={"X-POS-Operator": ""}).status_code == 409
    assert db.query(PosOrder).count() == db.query(PosOrderPayment).count() == 0
