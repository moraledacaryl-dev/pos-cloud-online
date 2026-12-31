"""Synthetic POS Settings requests. No remote calls, orders, grants, or permission seeding."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import api_router, reception_breakfast
from app.api.deps import get_current_user
from app.db.database import Base, get_db
from app.models.entities import CatalogItem, Outlet, Register, RegisterSession, User
from app.models.staff_identity import PosUserStaffLink, StaffIdentity
from app.services.pos_service import today_iso

PATH = '/api/system-settings?breakfast_check=true'
HEADERS = {'X-POS-Operator': '1.1'}


@pytest.fixture
def setup(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    day = today_iso()
    with Session(engine) as db:
        owner = User(id=1, username='fixture-owner', role='owner', hashed_password='unused')
        staff = User(id=2, username='fixture-login', role='staff', hashed_password='unused')
        identity = StaffIdentity(id=3, source_staff_id=81, employee_code='F-81', display_name='Fixture Reception')
        db.add_all([owner, staff, identity, PosUserStaffLink(user_id=2, staff_identity_id=3),
                    Outlet(id=1, code='F', name='Fixture'),
                    Register(id=4, outlet_id=1, name='Fixture register', code='F4'),
                    RegisterSession(id=5, register_id=4, session_code='F5', opened_by_user_id=1,
                                    shift_name='Early', status='open', business_date=day),
                    CatalogItem(id=6, menu_item_name='Rice', display_name='Rice', category_name='Breakfast',
                                prep_station='kitchen', price=100, sku_code='F6')])
        db.commit()
        for key, value in {'RECEPTION_BREAKFAST_ENABLED': 'true', 'RECEPTION_BREAKFAST_USER_IDS': '[2]',
                           'RECEPTION_BREAKFAST_REGISTER_ID': '4', 'BREAKFAST_PRESELECTION_ENABLED': 'true',
                           'BREAKFAST_DRINK_STATION': 'cafe'}.items():
            monkeypatch.setenv('POS_' + key, value)
        rows = [dict(confirmed=True, booking_id=9191, service_date=day, included_count=1, available_included_slots=[1],
                     room_name='Private room', plans=[dict(guest_slot=1, status='planned', catalog_item_id=6,
                                                          meal_name='Rice', revision=1, note='Private note', drink_choice='sikwate')])]
        calls = []

        def source(path):
            calls.append(path)
            return rows

        monkeypatch.setattr(reception_breakfast, 'call', source)
        app = FastAPI()
        app.include_router(api_router, prefix='/api')
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_current_user] = lambda: owner
        with TestClient(app) as client:
            yield db, client, rows, calls
    engine.dispose()


def check(client):
    response = client.get(PATH, headers=HEADERS)
    assert response.status_code == 200, response.text
    assert 'no-store' in response.headers['cache-control']
    assert not any(private in response.text for private in ['9191', 'Private', 'unused', 'booking_id', 'price'])
    return response.json()


def test_exact_read_only_and_switches(setup, monkeypatch):
    db, client, _, calls = setup
    statements = []
    event.listen(db.get_bind(), 'before_cursor_execute', lambda conn, cursor, sql, *args: statements.append(sql))
    result = check(client)
    assert statements and all(sql.lstrip().upper().startswith('SELECT') for sql in statements)
    assert result['people'] == [dict(login='fixture-login', listed=True, active_staff=True,
                                      staff_name='Fixture Reception', password_pending=False)]
    checks = result['checks']
    assert checks['Manila shift'] == 'Early' and checks['Register'] == 'Fixture register'
    assert checks['Drink station'] == 'Café' and checks['Kitchen menu'] == 'Kitchen routing matches'
    assert checks['Accounting'] == 'Booking IDs and pending meals match'
    monkeypatch.delenv('POS_RECEPTION_BREAKFAST_ENABLED')
    monkeypatch.delenv('POS_RECEPTION_BREAKFAST_REGISTER_ID')
    monkeypatch.delenv('POS_RECEPTION_BREAKFAST_USER_IDS')
    db.get(User, 2).must_change_password = True
    db.commit()
    result = check(client)
    assert result['people'][0]['password_pending'] and not result['people'][0]['listed']
    assert result['checks']['Reception sending'] == 'Off' and result['checks']['Breakfast planning'] == 'On'
    assert 'missing' in result['checks']['Register']
    monkeypatch.delenv('POS_BREAKFAST_PRESELECTION_ENABLED')
    assert check(client)['checks']['Breakfast planning'] == 'Off'
    assert calls == ['allowances/' + today_iso()]


def test_owner_and_operator_only(setup):
    db, client, _, calls = setup
    actor = db.get(User, 1)
    assert client.get(PATH, headers={'X-POS-Operator': '1.2'}).status_code == 409
    for role in ('staff', 'guest', 'service', 'admin', 'cashier', 'manager'):
        actor.role = role
        response = client.get(PATH, headers=HEADERS)
        assert response.status_code == 403 and 'fixture-login' not in response.text
    actor.role = 'owner'
    actor.must_change_password = True
    assert client.get(PATH, headers=HEADERS).status_code == 403
    actor.must_change_password = False
    actor.is_active = False
    assert client.get(PATH, headers=HEADERS).status_code == 403
    assert not calls


def test_scope_drift_and_invalid_register(setup, monkeypatch):
    db, client, _, _ = setup
    db.get(StaffIdentity, 3).is_active = False
    db.get(User, 2).role = 'cashier'
    db.get(RegisterSession, 5).opened_by_user_id = 2
    db.commit()
    result = check(client)
    assert result['people'][0]['staff_name'] is None and not result['people'][0]['active_staff']
    assert 'independent' in result['checks']['Manila shift']
    session = db.get(RegisterSession, 5)
    session.opened_by_user_id = 1
    session.business_date = '2020-01-01'
    db.commit()
    assert 'today' in check(client)['checks']['Manila shift']
    session.business_date = today_iso()
    session.shift_name = ' '
    db.commit()
    assert 'named' in check(client)['checks']['Manila shift']
    db.get(Register, 4).is_active = False
    db.commit()
    assert 'inactive' in check(client)['checks']['Register']
    monkeypatch.setenv('POS_RECEPTION_BREAKFAST_USER_IDS', json.dumps([2, 2]))
    assert check(client)['checks']['Named list'] == 'Missing or invalid'


def test_source_and_menu_drift(setup, monkeypatch):
    db, client, rows, _ = setup
    monkeypatch.setenv('POS_BREAKFAST_DRINK_STATION', 'kitchen')
    db.get(CatalogItem, 6).prep_station = 'bar'
    db.commit()
    checks = check(client)['checks']
    assert 'Check' in checks['Drink station'] and 'Check' in checks['Kitchen menu']
    assert 'Review' in checks['Accounting']
    db.get(CatalogItem, 6).is_available = False
    db.commit()
    assert 'No eligible' in check(client)['checks']['Kitchen menu']
    rows[0]['available_included_slots'] = []
    assert 'conflicting' in check(client)['checks']['Accounting']
    rows.append(rows[0])
    rows[0]['plans'] = []
    assert 'invalid' in check(client)['checks']['Accounting']
    rows.pop()
    rows[0]['service_date'] = '2020-01-01'
    assert 'invalid' in check(client)['checks']['Accounting']
    rows[0]['service_date'] = today_iso()
    rows[0]['booking_id'] = True
    assert 'invalid' in check(client)['checks']['Accounting']
    rows.clear()
    assert 'No confirmed' in check(client)['checks']['Accounting']

    def offline(path):
        raise reception_breakfast.BreakfastUnavailable('Private source error')

    monkeypatch.setattr(reception_breakfast, 'call', offline)
    assert 'Unavailable' in check(client)['checks']['Accounting']


def test_normal_settings_keep_existing_permissions_and_payload(setup):
    db, client, _, calls = setup
    result = client.get('/api/system-settings')
    assert result.status_code == 200
    assert set(result.json()) == {'accounting_sync', 'receipt_profile', 'ui_preferences'}
    db.get(User, 1).role = 'staff'
    db.commit()
    assert client.get('/api/system-settings').status_code == 403
    assert not calls


def test_wrong_register_and_closed_shift(setup, monkeypatch):
    db, client, _, _ = setup
    db.add(Register(id=7, outlet_id=1, code='F7', name='Other register'))
    db.commit()
    monkeypatch.setenv('POS_RECEPTION_BREAKFAST_REGISTER_ID', '7')
    assert 'named open shift' in check(client)['checks']['Manila shift']
    monkeypatch.setenv('POS_RECEPTION_BREAKFAST_REGISTER_ID', '4')
    db.get(RegisterSession, 5).status = 'closed'
    db.add(RegisterSession(register_id=7, session_code='OTHER', opened_by_user_id=1,
                           shift_name='Early', business_date=today_iso(), status='open'))
    db.commit()
    assert 'named open shift' in check(client)['checks']['Manila shift']
