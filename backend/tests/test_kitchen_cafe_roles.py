from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import breakfast as breakfast_api
from app.api.deps import get_current_user
from app.api.kitchen import router as kitchen_router
from app.api.orders import router as orders_router
from app.api.recipes import router as recipes_router
from app.api.system_settings import router as settings_router
from app.db.database import Base, get_db
from app.models.entities import AuditLog, Permission, Role, User, UserPermissionOverride, UserRole
from app.services.permission_service import ROLE_PERMISSION_PRESETS, ensure_permissions_seed, get_user_permission_keys
from app.services.pos_service import today_iso


def test_kitchen_and_cafe_have_different_authenticated_workspaces(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    users = {}
    with Session(engine) as db:
        ensure_permissions_seed(db)
        for role in ('kitchen', 'cafe', 'barista', 'cashier', 'owner', 'manager'):
            user = User(username=f'test-{role}', role=role, is_active=True, hashed_password='unused-test-value')
            db.add(user)
            db.flush()
            users[role] = user.id
        cashier_role = db.query(Role).filter_by(code='cashier').one()
        register_pay = db.query(Permission).filter_by(key='pos.use').one()
        # Existing mixed assignments should not accidentally turn a kitchen
        # login into a sales terminal.
        db.add(UserRole(user_id=users['kitchen'], role_id=cashier_role.id))
        db.add(UserPermissionOverride(user_id=users['kitchen'], permission_id=register_pay.id, is_allowed=True))
        db.commit()
        assert get_user_permission_keys(db, db.get(User, users['kitchen'])) == {'kitchen.view', 'recipes.view'}
        assert get_user_permission_keys(db, db.get(User, users['cafe'])) == ROLE_PERMISSION_PRESETS['cashier'] | {'kitchen.view'}
        assert db.query(Role).filter_by(code='cafe').one().is_active

    service = FastAPI()
    service.include_router(kitchen_router, prefix='/kitchen')
    service.include_router(breakfast_api.router, prefix='/breakfast')
    monkeypatch.setattr(breakfast_api,'call',lambda path:[])
    service.include_router(orders_router, prefix='/orders')
    service.include_router(recipes_router, prefix='/recipes')
    service.include_router(settings_router, prefix='/system-settings')
    active_role = 'kitchen'

    def db_for_test():
        with Session(engine) as db:
            yield db

    def user_for_test():
        with Session(engine) as db:
            yield db.get(User, users[active_role])

    service.dependency_overrides[get_db] = db_for_test
    service.dependency_overrides[get_current_user] = user_for_test
    with TestClient(service) as client:
        assert client.get('/kitchen/tickets?station=kitchen').status_code == 200
        assert client.get('/recipes/dishes').status_code == 200
        assert client.get('/orders').status_code == 403
        assert client.get('/breakfast/choices').status_code == 403
        denied={'client_request_id':str(uuid4()),'register_session_id':1,'booking_id':1,'service_date':today_iso(),'expected_additional_price':'200.00','choices':[{'guest_slot':1,'charge_kind':'included','catalog_item_id':1}]}
        assert client.post('/breakfast/orders',json=denied).status_code==403

        active_role = 'cafe'
        assert client.get('/kitchen/tickets?station=cafe').status_code == 200
        assert client.get('/orders').status_code == 200

        active_role = 'cashier'
        assert client.get('/orders').status_code == 200
        assert client.get('/breakfast/choices').status_code==200
        assert client.get('/kitchen/tickets').status_code == 403


        active_role = 'barista'
        assert client.get('/kitchen/tickets?station=cafe').status_code == 200
        assert client.get('/breakfast/choices').status_code==200
        assert client.get('/orders').status_code == 200

        active_role = 'manager'
        settings = '/system-settings/role-access'
        assert client.get(settings).json()['can_edit'] is False
        allow_kitchen_checkout = {'tickets': True, 'terminal': True, 'recipes': True}
        assert client.put(settings + '/kitchen', json=allow_kitchen_checkout).status_code == 403

        active_role = 'owner'
        profiles = client.get(settings).json()
        assert profiles['can_edit'] is True
        assert profiles['roles']['kitchen'] == {'tickets': True, 'terminal': False, 'recipes': True}
        assert profiles['roles']['barista'] == {'tickets': True, 'terminal': True, 'recipes': True}
        assert client.put(settings + '/owner', json=allow_kitchen_checkout).status_code == 404
        assert client.put(settings + '/kitchen', json={**allow_kitchen_checkout, 'users.manage': True}).status_code == 422
        assert client.put(settings + '/cafe', json={'tickets': False, 'terminal': False, 'recipes': False}).status_code == 422
        assert client.put(settings + '/kitchen', json=allow_kitchen_checkout).status_code == 200
        assert client.put(settings + '/barista', json={'tickets': True, 'terminal': False, 'recipes': False}).status_code == 200

        active_role = 'kitchen'
        assert client.get('/orders').status_code == 200
        active_role = 'barista'
        assert client.get('/orders').status_code == 403
        assert client.get('/recipes/dishes').status_code == 403
        assert client.get('/kitchen/tickets?station=cafe').status_code == 200
        active_role = 'cafe'
        assert client.get('/orders').status_code == 200

    with Session(engine) as db:
        assert db.query(AuditLog).filter_by(action='security.role_workspace_access_updated').count() == 2
