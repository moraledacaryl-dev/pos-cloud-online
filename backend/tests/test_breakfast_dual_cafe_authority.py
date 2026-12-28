import json
from datetime import date

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.database import Base
from app.models.entities import Permission, Role, SystemSetting, User, UserPermissionOverride, UserRole
from app.services import breakfast_preparation as prep
from app.services.permission_service import ensure_permissions_seed, get_user_permission_keys
from app.services.pos_service import today_iso


@pytest.fixture
def authority(monkeypatch):
    monkeypatch.setenv('POS_BREAKFAST_PRESELECTION_ENABLED', 'true')
    monkeypatch.setenv('POS_BREAKFAST_DRINK_STATION', 'cafe')
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        ensure_permissions_seed(db)
        user = User(username='synthetic-dual-worker', hashed_password='fixture-only', role='kitchen', is_active=True)
        db.add(user)
        db.commit()
        barista = db.query(Role).filter_by(code='barista').one()
        yield db, user, barista
    engine.dispose()


def gateway(_):
    return [{'id': 'synthetic-plan', 'guest_slot': 1, 'meal_name': 'Pancakes',
             'note': 'No butter', 'drink_choice': 'sikwate'}]


def test_kitchen_secondary_barista_gets_only_breakfast_beverage_access(authority):
    db, user, barista = authority
    before = get_user_permission_keys(db, user)
    assert before == {'kitchen.view', 'recipes.view'}
    assert prep.roles(db, user) == (True, False)
    original = prep.plan(db, date.fromisoformat(today_iso()), user, gateway)
    assert 'meal_name' in original['plans'][0] and 'drink_name' not in original['plans'][0]
    db.add(UserRole(user_id=user.id, role_id=barista.id))
    db.commit()
    assert get_user_permission_keys(db, user) == before
    assert prep.roles(db, user) == (True, True)
    combined = prep.plan(db, date.fromisoformat(today_iso()), user, gateway)
    assert combined['plans'][0]['meal_name'] == 'Pancakes'
    assert combined['plans'][0]['drink_name'] == 'Sikwate'
    assert not {'pos.use', 'orders.manage', 'cash.manage', 'room_charges.manage', 'users.manage'} & get_user_permission_keys(db, user)
    assert prep.tasks(db, user) == []
    link = db.query(UserRole).filter_by(user_id=user.id, role_id=barista.id).one()
    db.delete(link)
    db.commit()
    assert prep.roles(db, user) == (True, False)


def test_dual_authority_deny_and_station_boundaries(authority, monkeypatch):
    db, user, barista = authority
    db.add(UserRole(user_id=user.id, role_id=barista.id))
    db.commit()
    monkeypatch.setenv('POS_BREAKFAST_DRINK_STATION', 'bar')
    assert prep.roles(db, user) == (True, False)
    monkeypatch.setenv('POS_BREAKFAST_DRINK_STATION', 'cafe')
    setting = SystemSetting(key='operational_role_access.barista',
                            value_json=json.dumps({'tickets': False, 'terminal': True, 'recipes': True}))
    db.add(setting)
    db.commit()
    assert prep.roles(db, user) == (True, False)
    db.delete(setting)
    permission = db.query(Permission).filter_by(key='kitchen.view').one()
    denial = UserPermissionOverride(user_id=user.id, permission_id=permission.id, is_allowed=False)
    db.add(denial)
    db.commit()
    assert prep.roles(db, user) == (True, False)
    assert 'kitchen.view' not in get_user_permission_keys(db, user)
    with pytest.raises(PermissionError):
        prep.transition(db, 999, 'in_progress', user)
    db.delete(denial)
    db.commit()
    user.is_active = False
    db.commit()
    assert prep.roles(db, user) == (True, False)


def test_dual_role_via_actual_preparation_routes(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.pool import StaticPool

    from app.api import breakfast as breakfast_api
    from app.api.deps import get_current_user
    from app.db.database import get_db

    monkeypatch.setenv('POS_BREAKFAST_PRESELECTION_ENABLED', 'true')
    monkeypatch.setenv('POS_BREAKFAST_DRINK_STATION', 'cafe')
    monkeypatch.setattr(breakfast_api, 'call', gateway)
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        ensure_permissions_seed(db)
        user = User(username='synthetic-dual-api', hashed_password='fixture-only', role='kitchen', is_active=True)
        db.add(user)
        db.flush()
        user_id = user.id
        role_id = db.query(Role).filter_by(code='cafe').one().id
        db.commit()

    service = FastAPI()
    service.include_router(breakfast_api.router, prefix='/breakfast')

    def get_session():
        with Session(engine) as db:
            yield db

    def get_worker():
        with Session(engine) as db:
            yield db.get(User, user_id)

    service.dependency_overrides[get_db] = get_session
    service.dependency_overrides[get_current_user] = get_worker

    with TestClient(service) as client:
        path = '/breakfast/preparation-plan?service_date=' + today_iso()
        original = client.get(path)
        assert original.status_code == 200
        assert original.json()['food'] is True and original.json()['drink'] is False
        with Session(engine) as db:
            db.add(UserRole(user_id=user_id, role_id=role_id))
            db.commit()
        combined = client.get(path)
        assert combined.status_code == 200
        assert combined.json()['food'] is True and combined.json()['drink'] is True
        assert client.get('/breakfast/choices').status_code == 403
        assert client.get('/breakfast/drink-tasks').status_code == 200
        with Session(engine) as db:
            link = db.query(UserRole).filter_by(user_id=user_id, role_id=role_id).one()
            db.delete(link)
            db.commit()
        assert client.post('/breakfast/drink-tasks/999/status', json={'status': 'in_progress'}).status_code == 403
    engine.dispose()


def test_full_combo_preparation_and_workspace_follow_settings(authority, monkeypatch):
    db,user,_=authority
    user.role='kitchen_barista'
    db.commit()
    assert prep.roles(db,user) == (True,True)
    assert {'pos.use','kitchen.view','recipes.view'} <= get_user_permission_keys(db,user)
    monkeypatch.setenv('POS_BREAKFAST_DRINK_STATION','bar')
    assert prep.roles(db,user) == (True,False)
    monkeypatch.setenv('POS_BREAKFAST_DRINK_STATION','cafe')
    db.add(SystemSetting(key='operational_role_access.barista',value_json=json.dumps({'tickets':False,'terminal':False,'recipes':True})))
    db.commit()
    assert prep.roles(db,user) == (True,False)
    assert 'pos.use' not in get_user_permission_keys(db,user)


def test_combined_ticket_shortcuts_follow_each_workspace_and_named_denial(authority):
    from app.api.auth import me

    db, user, _ = authority
    user.role = 'kitchen_barista'
    user.must_change_password = False
    db.commit()
    assert me(user, db)['ticket_stations'] == ['kitchen', 'cafe']
    barista = SystemSetting(key='operational_role_access.barista',
                            value_json=json.dumps(dict(tickets=False, terminal=True, recipes=True)))
    db.add(barista)
    db.commit()
    assert me(user, db)['ticket_stations'] == ['kitchen']
    barista.value_json = json.dumps(dict(tickets=True, terminal=True, recipes=True))
    db.add(SystemSetting(key='operational_role_access.kitchen',
                         value_json=json.dumps(dict(tickets=False, terminal=False, recipes=True))))
    db.commit()
    assert me(user, db)['ticket_stations'] == ['cafe']
    user.must_change_password = True
    db.commit()
    assert me(user, db)['ticket_stations'] == []
    user.must_change_password = False
    permission = db.query(Permission).filter_by(key='kitchen.view').one()
    db.add(UserPermissionOverride(user_id=user.id, permission_id=permission.id, is_allowed=False))
    db.commit()
    payload = me(user, db)
    assert 'kitchen.view' not in payload['permissions'] and payload['ticket_stations'] == []
