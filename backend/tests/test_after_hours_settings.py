from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import after_hours, sessions
from app.api.deps import get_current_user
from app.db.database import Base, get_db
from app.models.entities import (
    AuditLog,
    CashMovement,
    CatalogItem,
    Outlet,
    PosOrder,
    PosOrderPayment,
    Register,
    RegisterSession,
    SyncOutboxEvent,
    User,
)
from app.models.staff_identity import PosUserStaffLink, StaffIdentity
from app.schemas.common import RegisterSessionClose, RegisterSessionOpen
from app.services import pos_service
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
        item=CatalogItem(menu_item_name='Fixture snack',display_name='Fixture snack',inventory_variant_id='fixture-variant',is_active=True,is_available=True,price=50)
        owner=User(username='fixture-owner',role='owner',hashed_password='not-a-credential',is_active=True)
        db.add_all([employee,owner,identity,outlet,item]);db.flush()
        register=Register(outlet_id=outlet.id,code='FIX-R',name='Fixture register',is_active=True,accounting_financial_account_id=41)
        db.add_all([register,PosUserStaffLink(user_id=employee.id,staff_identity_id=identity.id)]);db.flush()
        shift=RegisterSession(register_id=register.id,session_code='FIX-SHIFT',business_date=today_iso(),shift_name='Fixture night',status='open',opened_by_user_id=owner.id)
        db.add(shift);db.commit()
        actor=SimpleNamespace(id=employee.id,username='fixture-security',role='staff',is_active=True,must_change_password=False)
        app=FastAPI();app.include_router(after_hours.router,prefix='/after-hours');app.include_router(sessions.router,prefix='/register-sessions')
        app.dependency_overrides[get_db]=lambda:db
        app.dependency_overrides[get_current_user]=lambda:actor
        with TestClient(app) as client:
            path='/after-hours/settings'
            assert client.get(path).status_code==403
            actor.role='owner';actor.username='fixture-owner';actor.id=owner.id
            initial=client.get(path).json()
            assert initial['policy']['enabled'] is False and initial['runtime_enabled'] is False
            assert initial['users']==[{'id':employee.id,'name':'fixture-security'}]
            selected={'enabled':False,'user_ids':[employee.id],'item_ids':[item.id],
                      'register_id':register.id,'shift_name':'Fixture night','start':'21:00','end':'06:00',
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
            actor.role='staff';actor.id=employee.id;actor.username=employee.username
            assert client.put(path,json=command).status_code==403
            assert client.get('/after-hours/menu').status_code==403
            # Runtime override exists only in this fictional in-memory test.
            monkeypatch.setenv('POS_AFTER_HOURS_ENABLED','true')
            class FixedClock(datetime):
                @classmethod
                def now(cls,tz=None):
                    return datetime(2026,1,2,14,tzinfo=UTC)
            monkeypatch.setattr(after_hours,'datetime',FixedClock)
            actor.role='owner';actor.id=owner.id;actor.username=owner.username
            enabled=client.put(path,json={'expected_revision':saved.json()['revision'],'policy':{**selected,'enabled':True}})
            assert enabled.status_code==200,enabled.text
            actor.role='staff';actor.id=employee.id;actor.username=employee.username
            menu=client.get('/after-hours/menu')
            assert menu.status_code==200,menu.text
            assert [item_row['id'] for item_row in menu.json()['items']]==[item.id]
            assert 'accounting_financial_account_id' not in menu.text
            sale={'client_request_id':str(uuid4()),'expected_session_id':shift.id,'lines':[{'catalog_item_id':item.id,'quantity':2}]}
            assert client.post('/after-hours/orders',json={**sale,'lines':[{'catalog_item_id':999,'quantity':1}]}).status_code==403
            assert client.post('/after-hours/orders',json={**sale,'lines':[{'catalog_item_id':item.id,'quantity':1,'discount_amount':1}]}).status_code==422
            created=client.post('/after-hours/orders',json=sale)
            assert created.status_code==200,created.text
            order_id=created.json()['id']
            assert client.post('/after-hours/orders',json=sale).json()['id']==order_id
            assert db.query(PosOrder).count()==1 and db.get(PosOrder,order_id).cashier_user_id==employee.id
            pay=f'/after-hours/orders/{order_id}/pay'
            assert client.post(pay,json={'tender':'cash','amount_received':'1.00'}).status_code==400
            assert client.post(pay,json={'tender':'card','amount_received':'100.00','reference':'FIX'}).status_code==403
            result=client.post(pay,json={'tender':'cash','amount_received':'100.00'})
            assert result.status_code==200,result.text
            assert result.json()['status']=='paid' and 'receipt_profile' in result.json()
            counts=[db.query(model).count() for model in (PosOrder,PosOrderPayment,CashMovement,SyncOutboxEvent)]
            assert counts[0]==counts[1]==counts[2]==1 and counts[3]>0
            assert client.post(pay,json={'tender':'cash','amount_received':'100.00'}).json()==result.json()
            assert client.post(pay,json={'tender':'cash','amount_received':'101.00'}).status_code==409
            assert counts==[db.query(model).count() for model in (PosOrder,PosOrderPayment,CashMovement,SyncOutboxEvent)]
            # At local midnight, the exact prior session is stale. No Security
            # request can open/close it or move the drawer; the normal authorized
            # session lifecycle is used only in this fictional database.
            next_day=(date.fromisoformat(today_iso())+timedelta(days=1)).isoformat()
            monkeypatch.setattr(after_hours,'today_iso',lambda:next_day)
            monkeypatch.setattr(pos_service,'today_iso',lambda:next_day)
            class OvernightClock(datetime):
                @classmethod
                def now(cls,tz=None):
                    return datetime(2026,1,2,17,tzinfo=UTC)
            monkeypatch.setattr(after_hours,'datetime',OvernightClock)
            assert client.get('/after-hours/menu').status_code==409
            assert client.post('/after-hours/orders',json=sale).status_code==409
            assert client.post('/register-sessions/open',json={'register_id':register.id,'business_date':next_day,'shift_name':'Fixture night'}).status_code==403
            assert client.post(f'/register-sessions/{shift.id}/close',json={'closing_actual_cash':100}).status_code==403
            assert counts==[db.query(model).count() for model in (PosOrder,PosOrderPayment,CashMovement,SyncOutboxEvent)]
            pos_service.close_register_session(db,shift.id,RegisterSessionClose(closing_actual_cash=100,sign_off_name='Fixture owner'),user_id=owner.id)
            assert client.get('/after-hours/menu').status_code==409
            wrong=pos_service.open_register_session(db,RegisterSessionOpen(register_id=register.id,business_date=next_day,shift_name='Morning'),user_id=owner.id)
            assert client.get('/after-hours/menu').status_code==409
            pos_service.close_register_session(db,wrong['id'],RegisterSessionClose(closing_actual_cash=0,sign_off_name='Fixture owner'),user_id=owner.id)
            current=pos_service.open_register_session(db,RegisterSessionOpen(register_id=register.id,business_date=next_day,shift_name='Fixture night'),user_id=owner.id)
            menu=client.get('/after-hours/menu')
            assert menu.status_code==200,menu.text
            assert menu.json()['session_id']==current['id'] and menu.json()['business_date']==next_day
            # Old request cannot be moved to the successor shift even if its
            # UUID was never used. Existing payment is not duplicated.
            assert client.post('/after-hours/orders',json=sale).status_code==409
            assert client.post('/after-hours/orders',json={**sale,'client_request_id':str(uuid4())}).status_code==409
            assert client.post('/after-hours/orders',json={**sale,'expected_session_id':current['id']}).status_code==409
            assert client.post(pay,json={'tender':'cash','amount_received':'100.00'}).status_code==404
            assert db.query(PosOrder).count()==1 and db.query(PosOrderPayment).count()==1
            fresh={**sale,'client_request_id':str(uuid4()),'expected_session_id':current['id']}
            next_sale=client.post('/after-hours/orders',json=fresh)
            assert next_sale.status_code==200,next_sale.text
            assert db.get(PosOrder,next_sale.json()['id']).register_session_id==current['id']
            assert db.query(AuditLog).filter_by(action='security.after_hours_policy_updated').count()==2
            assert db.query(PosOrderPayment).count()==1
            # Corrupt/synthetic ambiguous open state must fail closed rather
            # than select an arbitrary matching session.
            duplicate=RegisterSession(register_id=register.id,session_code='FIX-AMBIGUOUS',business_date=next_day,
                                      shift_name='Fixture night',status='open',opened_by_user_id=owner.id)
            db.add(duplicate);db.commit()
            assert client.get('/after-hours/menu').status_code==409
            db.delete(duplicate);db.commit()
            actor.id=999
            assert client.get(f'/after-hours/orders/{order_id}').status_code==403
    engine.dispose()
