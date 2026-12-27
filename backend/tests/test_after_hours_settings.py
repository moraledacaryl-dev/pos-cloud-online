from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import after_hours
from app.api.deps import get_current_user
from app.db.database import Base, get_db
from app.models.entities import AuditLog, CatalogItem, Outlet, PosOrder, Register, RegisterSession, User
from app.models.staff_identity import PosUserStaffLink, StaffIdentity
from app.services.pos_service import today_iso


def test_owner_only_settings_are_audited_and_default_off(monkeypatch):
    engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    monkeypatch.delenv('POS_AFTER_HOURS_ENABLED',raising=False)
    async def fixture_accounts(_db):
        return [{'id':41,'account_type':'cash_drawer','currency':'PHP','is_active':True},
                {'id':42,'account_type':'bank','currency':'PHP','is_active':True}]
    monkeypatch.setattr(after_hours,'fetch_accounting_financial_accounts',fixture_accounts)
    with Session(engine) as db:
        employee=User(username='fixture-security',role='staff',hashed_password='not-a-credential',is_active=True)
        identity=StaffIdentity(source_staff_id=101,employee_code='FIX-S',display_name='Fixture Security',is_active=True)
        outlet=Outlet(code='FIX',name='Fixture outlet',is_active=True)
        item=CatalogItem(menu_item_name='Fixture snack',display_name='Fixture snack',inventory_variant_id='fixture-variant',is_active=True,is_available=True)
        db.add_all([employee,identity,outlet,item]);db.flush()
        register=Register(outlet_id=outlet.id,code='FIX-R',name='Fixture register',is_active=True,accounting_financial_account_id=41)
        db.add_all([register,PosUserStaffLink(user_id=employee.id,staff_identity_id=identity.id)]);db.flush()
        shift=RegisterSession(register_id=register.id,session_code='FIX-SHIFT',business_date=today_iso(),shift_name='Fixture night',status='open')
        db.add(shift);db.commit()
        actor=SimpleNamespace(id=employee.id,username='fixture-security',role='staff',is_active=True,must_change_password=False)
        app=FastAPI();app.include_router(after_hours.router,prefix='/after-hours')
        app.dependency_overrides[get_db]=lambda:db
        app.dependency_overrides[get_current_user]=lambda:actor
        with TestClient(app) as client:
            path='/after-hours/settings'
            assert client.get(path).status_code==403
            actor.role='owner';actor.username='fixture-owner'
            initial=client.get(path).json()
            assert initial['policy']['enabled'] is False and initial['runtime_enabled'] is False
            assert initial['users']==[{'id':employee.id,'name':'fixture-security'}]
            selected={'enabled':False,'user_ids':[employee.id],'item_ids':[item.id],
                      'register_id':register.id,'shift_session_id':shift.id,'start':'21:00','end':'06:00',
                      'tender_accounts':{'cash':41}}
            command={'expected_revision':initial['revision'],'policy':selected}
            assert client.put(path,json={**command,'policy':{**selected,'enabled':True}}).status_code==409
            assert client.put(path,json={**command,'policy':{**selected,'tender_accounts':{'cash':42}}}).status_code==422
            saved=client.put(path,json=command)
            assert saved.status_code==200,saved.text
            assert saved.json()['policy']['enabled'] is False
            assert client.put(path,json=command).status_code==409
            assert client.put(path,json={'expected_revision':saved.json()['revision'],'policy':selected}).status_code==200
            assert db.query(AuditLog).filter_by(action='security.after_hours_policy_updated').count()==1
            assert db.query(PosOrder).count()==0
            actor.role='staff'
            assert client.put(path,json=command).status_code==403
    engine.dispose()
