"""Synthetic full API flow for temporary staff and reset credentials."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import kitchen
from app.core.settings import settings
from app.db.database import Base, get_db
from app.main import app
from app.models.entities import User
from app.services.auth_service import hash_password
from app.services.permission_service import ensure_permissions_seed

OWNER = 'TestOwner-Only-975'
INITIAL = 'TestTemp-Only-976'
PERSONAL = 'Personal-Jewel-977'
RESET = 'TestReset-Only-978'
NEW = 'Personal-Pearl-979'


@pytest.fixture
def synthetic(monkeypatch):
    monkeypatch.setattr(settings, 'environment', 'test')
    monkeypatch.setattr(settings, 'rate_limit_enabled', False)
    monkeypatch.setattr(settings, 'secret_key', 'synthetic-pos-only-signing-key-change-2026')
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        ensure_permissions_seed(db)
        db.add(User(username='test-owner', role='owner', hashed_password=hash_password(OWNER)))
        db.add(User(username='legacy', role='cashier', hashed_password=hash_password(OWNER)))
        db.commit()
    def override():
        with factory() as db:
            yield db
    app.dependency_overrides[get_db] = override
    monkeypatch.setattr(kitchen, 'SessionLocal', factory)
    try:
        yield TestClient(app), factory
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()


def login(client, username, password):
    return client.post('/api/auth/login', json={'username': username, 'password': password})


def bearer(payload):
    return {'Authorization': f"Bearer {payload['access_token']}"}


def change(client, creds, current, new):
    return client.post('/api/auth/change-password', headers=bearer(creds),
                       json={'current_password': current, 'new_password': new})


def test_owner_issues_temp_and_staff_cannot_use_pos_until_change(synthetic):
    client, _ = synthetic
    owner = login(client, 'test-owner', OWNER).json()
    assert owner['user']['must_change_password'] is False
    legacy = login(client, 'legacy', OWNER).json()
    assert legacy['user']['must_change_password'] is False
    created = client.post('/api/auth/users', headers=bearer(owner), json={
        'username': 'new-manager', 'password': INITIAL, 'role': 'manager',
    })
    assert created.status_code == 200, created.text
    assert created.json()['must_change_password'] is True
    uid = created.json()['id']
    temporary = login(client, 'new-manager', INITIAL).json()
    assert temporary['user']['must_change_password'] is True
    assert temporary['user']['permissions'] == []
    assert client.get('/api/auth/me', headers=bearer(temporary)).status_code == 200
    for method, path, payload in [
        ('GET', '/api/dashboard/summary', None), ('GET', '/api/auth/users', None),
        ('GET', '/api/catalog/items', None), ('GET', '/api/kitchen/tickets', None),
        ('POST', '/api/kitchen/stream-ticket', {}),
    ]:
        blocked = client.request(method, path, json=payload, headers=bearer(temporary))
        assert blocked.status_code == 428, (path, blocked.text)
        assert blocked.json()['detail']['code'] == 'password_change_required'
    assert client.post('/api/approvals/authorize', headers=bearer(legacy), json={
        'manager_username': 'new-manager', 'manager_password': INITIAL,
        'approval_type': 'discount', 'entity_type': 'order', 'protected_payload': {},
    }).status_code == 403
    rotated = client.post('/api/auth/refresh', json={'refresh_token': temporary['refresh_token']})
    assert rotated.status_code == 200 and rotated.json()['user']['must_change_password'] is True
    temporary2 = rotated.json()
    assert client.get('/api/catalog/items', headers=bearer(temporary2)).status_code == 428
    assert change(client, temporary, INITIAL, 'too-short').status_code == 422
    assert change(client, temporary, INITIAL, INITIAL).status_code == 422
    assert change(client, temporary, 'wrong-password', PERSONAL).status_code == 400
    changed = change(client, temporary2, INITIAL, PERSONAL)
    assert changed.status_code == 200, changed.text
    personal = changed.json()
    assert personal['user']['must_change_password'] is False
    assert client.get('/api/catalog/items', headers=bearer(personal)).status_code == 200
    assert login(client, 'new-manager', INITIAL).status_code == 401
    assert client.get('/api/auth/me', headers=bearer(temporary)).status_code == 401
    assert client.get('/api/auth/me', headers=bearer(temporary2)).status_code == 401
    assert client.post('/api/auth/refresh', json={'refresh_token': temporary2['refresh_token']}).status_code == 401
    stream = client.post('/api/kitchen/stream-ticket', headers=bearer(personal), json={})
    assert stream.status_code == 200, stream.text

    # Resetting a live account invalidates its previous session and stream ticket.
    reset = client.put(f'/api/auth/users/{uid}', headers=bearer(owner), json={'password': RESET})
    assert reset.status_code == 200 and reset.json()['must_change_password'] is True
    assert client.get('/api/auth/me', headers=bearer(personal)).status_code == 401
    assert client.post('/api/auth/refresh', json={'refresh_token': personal['refresh_token']}).status_code == 401
    assert client.get('/api/kitchen/stream', params={'ticket': stream.json()['ticket']}).status_code == 401
    assert login(client, 'new-manager', PERSONAL).status_code == 401
    reset_login = login(client, 'new-manager', RESET).json()
    assert reset_login['user']['must_change_password'] is True
    assert client.get('/api/catalog/items', headers=bearer(reset_login)).status_code == 428
    complete = change(client, reset_login, RESET, NEW)
    assert complete.status_code == 200
    assert client.get('/api/catalog/items', headers=bearer(complete.json())).status_code == 200
    # Changing unrelated account attributes must not force a password reset.
    unchanged = client.put(f'/api/auth/users/{uid}', headers=bearer(owner), json={'full_name': 'Synthetic Staff'})
    assert unchanged.status_code == 200 and unchanged.json()['must_change_password'] is False
    assert client.get('/api/auth/me', headers=bearer(owner)).status_code == 200


def test_browser_cookie_only_change_and_csrf(synthetic, monkeypatch):
    client, _ = synthetic
    monkeypatch.setattr(settings, 'environment', 'development')
    owner = login(client, 'test-owner', OWNER)
    assert owner.status_code == 200
    csrf = client.cookies['pos_csrf']
    assert client.post('/api/auth/users', headers={'x-csrf-token': csrf}, json={
        'username': 'tablet-staff', 'role': 'cashier', 'password': INITIAL,
    }).status_code == 200
    response = login(client, 'tablet-staff', INITIAL)
    assert response.status_code == 200 and response.json()['user']['must_change_password'] is True
    assert 'access_token' not in response.json()
    assert client.get('/api/catalog/items').status_code == 428
    assert client.post('/api/auth/change-password', json={
        'current_password': INITIAL, 'new_password': PERSONAL
    }).status_code == 403
    result = client.post('/api/auth/change-password', headers={'x-csrf-token': client.cookies['pos_csrf']},
                         json={'current_password': INITIAL, 'new_password': PERSONAL})
    assert result.status_code == 200, result.text
    assert result.json()['user']['must_change_password'] is False
    assert client.get('/api/catalog/items').status_code == 200
