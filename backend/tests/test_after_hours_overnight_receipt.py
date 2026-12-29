"""Fictional mixed-basket receipt, overnight custody, and exact source evidence."""
import asyncio
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import after_hours, orders, sessions, sync
from app.api.deps import get_current_user
from app.db.database import Base, get_db
from app.models.entities import (
    CashMovement,
    CatalogItem,
    ManagerApproval,
    Outlet,
    PosOrder,
    PosOrderPayment,
    Refund,
    RefundPayment,
    Register,
    RegisterSession,
    SyncOutboxEvent,
    SystemSetting,
    User,
)
from app.models.staff_identity import PosUserStaffLink, StaffIdentity
from app.schemas.common import RegisterSessionClose, RegisterSessionOpen
from app.services import category_sales_evidence, pos_service, sync_service
from app.services.after_hours_policy import AfterHoursPolicy
from app.services.permission_service import ensure_permissions_seed

SALE_DAY='2026-12-29'
NEXT_DAY='2026-12-30'


@pytest.fixture
def setup(monkeypatch):
    engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    clock={'day':SALE_DAY,'now':datetime(2026,12,29,15,55,tzinfo=UTC)} # 23:55 Manila
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):return clock['now']
    monkeypatch.setattr(after_hours,'datetime',Clock)
    monkeypatch.setattr(after_hours,'today_iso',lambda:clock['day'])
    monkeypatch.setattr(pos_service,'today_iso',lambda:clock['day'])
    monkeypatch.setenv('POS_AFTER_HOURS_ENABLED','true')
    monkeypatch.setattr(pos_service,'_publish_kds_refresh',lambda *a,**kw:None)
    with Session(engine) as db:
        ensure_permissions_seed(db)
        staff=User(username='fixture-guard',role='staff',hashed_password='fixture',is_active=True,must_change_password=False)
        owner=User(username='fixture-owner',role='owner',hashed_password='fixture',is_active=True,must_change_password=False)
        reception=User(username='fixture-reception',role='staff',hashed_password='fixture',is_active=True,must_change_password=False)
        identity=StaffIdentity(source_staff_id=9001,employee_code='FIX-G',display_name='Fixture guard',is_active=True)
        outlet=Outlet(code='FIX-OUTLET',name='Fixture outlet',is_active=True)
        items=[CatalogItem(menu_item_name=f'Fixture {name}',display_name=f'Fixture {name}',category_name=name,prep_station=station,
                           external_menu_item_id=7000+n,external_sku_id=8000+n,inventory_variant_id=f'fixture-{n}',sku_code=f'FIX-{n}',
                           is_active=True,is_available=True,price=price) for n,(name,station,price) in enumerate([('Chiller','bar',50),('Bar','bar',70),('Snack','kitchen',30)],1)]
        db.add_all([staff,owner,reception,identity,outlet,*items]);db.flush()
        register=Register(outlet_id=outlet.id,code='FIX-REGISTER',name='Fixture named drawer',is_active=True,accounting_financial_account_id=41)
        db.add_all([register,PosUserStaffLink(user_id=staff.id,staff_identity_id=identity.id)]);db.flush()
        shift=RegisterSession(register_id=register.id,session_code='FIX-NIGHT',business_date=SALE_DAY,shift_name='Fixture night',status='open',opened_by_user_id=owner.id)
        db.add(shift);db.flush()
        policy=AfterHoursPolicy(enabled=True,user_ids=[staff.id],item_ids=[i.id for i in items],register_id=register.id,shift_name='Fixture night',start='21:00',end='06:00',tender_accounts={'cash':41,'gcash':42})
        db.add(SystemSetting(key=after_hours.KEY,value_json=policy.model_dump_json()));db.commit()
        ids={'staff':staff.id,'owner':owner.id,'reception':reception.id,'register':register.id,'shift':shift.id,'items':[i.id for i in items]}
    actor={'role':'staff'}
    app=FastAPI()
    for module,path in ((after_hours,'/after-hours'),(orders,'/orders'),(sessions,'/register-sessions'),(sync,'/sync')):app.include_router(module.router,prefix=path)
    def local_db():
        with Session(engine) as db:yield db
    def local_user():
        with Session(engine) as db:yield db.get(User,ids[actor['role']])
    app.dependency_overrides[get_db]=local_db;app.dependency_overrides[get_current_user]=local_user
    with TestClient(app) as client:yield client,engine,actor,ids,clock
    engine.dispose()


def counts(db):
    return tuple(db.query(model).count() for model in (PosOrder,PosOrderPayment,Refund,RefundPayment,CashMovement,SyncOutboxEvent,ManagerApproval))


def sale(client,engine,ids,tender):
    assert client.get('/after-hours/menu').json()['business_date']==SALE_DAY
    request={'client_request_id':str(uuid4()),'expected_session_id':ids['shift'],'lines':[{'catalog_item_id':i,'quantity':n} for i,n in zip(ids['items'],(2,1,1))]}
    created=client.post('/after-hours/orders',json=request)
    assert created.status_code==200,created.text
    order=created.json();oid=order['id'];assert Decimal(str(order['total_amount']))==200
    assert client.post('/after-hours/orders',json=request).json()['id']==oid
    payment={'tender':tender,'amount_received':'200.00','reference':'FIX-GC' if tender=='gcash' else None}
    paid=client.post(f'/after-hours/orders/{oid}/pay',json=payment)
    assert paid.status_code==200,paid.text
    assert paid.json()['status']=='paid' and 'receipt_profile' in paid.json()
    assert len(paid.json()['lines'])==3 and len(paid.json()['payment_breakdown'])==1
    with Session(engine) as db:before=counts(db)
    assert client.post(f'/after-hours/orders/{oid}/pay',json=payment).json()==paid.json()
    with Session(engine) as db:
        assert counts(db)==before
        row=db.get(PosOrder,oid)
        assert row.order_uuid==str(uuid5(NAMESPACE_URL,'hidden-oasis-pos/order-create/'+request['client_request_id'])) and row.source_channel=='after_hours' and row.cashier_user_id==ids['staff']
        assert row.business_date==SALE_DAY and row.register_session_id==ids['shift']
        event=db.query(SyncOutboxEvent).filter_by(event_type='order.finalized',aggregate_id=oid).one()
        payload=json.loads(event.payload_json)
        assert payload['order_uuid']==row.order_uuid and payload['business_date']==SALE_DAY and payload['cashier_user_id']==ids['staff']
        assert payload['source_channel']=='after_hours' and len(payload['lines'])==3
    return request,paid.json(),payment,payload


def refund_body(order):
    return {'refund_mode':'lines','reason_text':'Fixture approved correction','lines':[{'order_line_id':order['lines'][0]['id'],'quantity':'1'}]}


def snapshot(db,shift):
    row=db.get(RegisterSession,shift)
    return counts(db),(row.closing_expected_cash,row.closing_actual_cash,row.variance_amount,row.status),[(e.id,e.payload_json,e.status) for e in db.query(SyncOutboxEvent).order_by(SyncOutboxEvent.id)]


@pytest.mark.parametrize('tender',['cash','gcash'])
def test_after_hours_mixed_receipt_and_exact_midnight_refunds(setup,monkeypatch,tender):
    client,engine,actor,ids,clock=setup
    request,order,payment,payload=sale(client,engine,ids,tender)
    oid=order['id'];path=f'/orders/{oid}/refunds';body=refund_body(order)
    actor['role']='reception';assert client.post('/after-hours/orders',json=request).status_code==403
    actor['role']='staff';assert client.post(path,json=body).status_code==403
    actor['role']='owner'
    if tender=='cash':
        # Same-session authorized cash refund still works.
        result=client.post(path,json=body);assert result.status_code==200,result.text
        assert Decimal(str(result.json()['refunded_amount']))==50
    actor['role']='staff';clock.update(day=NEXT_DAY,now=datetime(2026,12,29,16,5,tzinfo=UTC)) # 00:05 Manila
    assert client.get('/after-hours/menu').status_code==409
    assert client.post('/after-hours/orders',json=request).status_code==409
    assert client.post('/register-sessions/open',json={'register_id':ids['register'],'business_date':NEXT_DAY,'shift_name':'Fixture night'}).status_code==403
    actor['role']='owner'
    if tender=='cash':
        with Session(engine) as db:before=snapshot(db,ids['shift'])
        held=client.post(path,json=body);assert held.status_code==400 and 'owner drawer review' in held.text
        with Session(engine) as db:assert snapshot(db,ids['shift'])==before
    with Session(engine) as db:
        pos_service.close_register_session(db,ids['shift'],RegisterSessionClose(closing_actual_cash=150 if tender=='cash' else 0,sign_off_name='Fixture owner'),user_id=ids['owner'])
        successor=pos_service.open_register_session(db,RegisterSessionOpen(register_id=ids['register'],business_date=NEXT_DAY,shift_name='Fixture night'),user_id=ids['owner'])
    actor['role']='staff';assert client.get('/after-hours/menu').json()['session_id']==successor['id']
    assert client.post('/after-hours/orders',json=request).status_code==409
    assert client.post(f'/after-hours/orders/{oid}/pay',json=payment).status_code==404
    actor['role']='owner'
    with Session(engine) as db:closed=snapshot(db,ids['shift'])
    reversal=client.post(path,json=body)
    if tender=='cash':
        assert reversal.status_code==400 and 'owner drawer review' in reversal.text
        with Session(engine) as db: assert snapshot(db,ids['shift'])==closed
    else:
        assert reversal.status_code==200,reversal.text
        data=reversal.json();assert Decimal(str(data['refunded_amount']))==50
        assert data['payments'][0]['accounting_financial_account_id']==42
        with Session(engine) as db:
            assert snapshot(db,ids['shift'])[1]==closed[1] # the already closed drawer is unchanged
            assert db.query(CashMovement).count()==closed[0][4]
            refund_event=db.query(SyncOutboxEvent).filter_by(event_type='payment.refunded').one()
            assert json.loads(refund_event.payload_json)['order_id']==oid
    # Exact fictional mapping permits only provisional original-sale-day net.
    binding=[]
    for index,line in enumerate(payload['lines']):
        binding.append({key:line[key] for key in ('catalog_item_id','external_sku_id','external_menu_item_id','item_name_snapshot','prep_station','sku_code','inventory_variant_id','inventory_menu_item_id')}|{'category':'chiller' if index==0 else 'other'})
    raw=json.dumps({'revision':'fixture-exact','first_day':SALE_DAY,'last_day':NEXT_DAY,'items':binding})
    monkeypatch.setenv('POS_CATEGORY_EVIDENCE_ENABLED','true');monkeypatch.setenv('POS_CATEGORY_MAP_JSON',raw);monkeypatch.setenv('POS_CATEGORY_MAP_SHA256',sha256(raw.encode()).hexdigest())
    with Session(engine) as db:
        result=category_sales_evidence.read_pos_day(db,date.fromisoformat(SALE_DAY))
        assert result['holds'][0]['reason']=='check_inventory_sync'
        # Simulate acknowledgement only. No external calls, no evidence of actual costs.
        stock=db.query(SyncOutboxEvent).filter_by(event_type='inventory.sale_completed').one()
        stock.status='synced'
        stock.synced_at=SALE_DAY+'T22:00:00'
        # Historical identity must not change when today's editable catalog changes.
        db.get(CatalogItem,ids['items'][0]).sku_code='FIX-CHANGED'
        db.commit()
    with Session(engine) as db:
        result=category_sales_evidence.read_pos_day(db,date.fromisoformat(SALE_DAY))
        assert result['holds']==[] and result['categories']['chiller']=={'state':'pending_accounting','pos_net_centavos':5000,'verified_centavos':None}
        assert result['categories']['ice_cream']['pos_net_centavos'] is None
        assert category_sales_evidence.read_pos_day(db,date.fromisoformat(NEXT_DAY))['categories']['chiller']['pos_net_centavos'] is None
    raw_missing=json.dumps({'revision':'fixture-missing','first_day':SALE_DAY,'last_day':NEXT_DAY,'items':binding[:-1]})
    monkeypatch.setenv('POS_CATEGORY_MAP_JSON',raw_missing);monkeypatch.setenv('POS_CATEGORY_MAP_SHA256',sha256(raw_missing.encode()).hexdigest())
    with Session(engine) as db:
        result=category_sales_evidence.read_pos_day(db,date.fromisoformat(SALE_DAY))
        assert result['holds'] and all(value['pos_net_centavos'] is None for value in result['categories'].values())
    # No Accounting call or second sale. The actual transport request is fictional.
    posted=[]
    class FakeClient:
        async def post(self,url,json):posted.append((url,json));return SimpleNamespace(status_code=200)
    from app.services.accounting_review_defaults import REVIEW_ROUTE_DEFAULTS
    asyncio.run(sync_service._push_order(FakeClient(),'https://accounting.fixture',REVIEW_ROUTE_DEFAULTS,payload))
    assert posted[0][0]=='https://accounting.fixture/integrations/pos-review/order'
    assert len(posted)==1 and posted[0][1]['external_id']==payload['order_uuid'] and posted[0][1]['order_date']==SALE_DAY
    assert len(posted[0][1]['lines'])==3
    for source, sent in zip(payload['lines'], posted[0][1]['lines']):
        assert sent['order_line_id'] == source['id'] and sent['line_total'] == source['line_total']
        assert sent['inventory_variant_id'] == source['inventory_variant_id'] and sent['sku_code'] == source['sku_code']


def test_mixed_receipt_with_local_line_is_visible_to_owner_as_suppressed_not_synced(setup):
    client,engine,actor,ids,clock=setup
    with Session(engine) as db:
        item=db.get(CatalogItem,ids['items'][-1]);item.external_menu_item_id=None;item.external_sku_id=None;db.commit()
    _,order,_,_=sale(client,engine,ids,'gcash')
    actor['role']='staff';assert client.get('/sync/outbox?status=suppressed').status_code==403
    actor['role']='owner';rows=client.get('/sync/outbox?status=suppressed').json()
    receipt=[row for row in rows if row['event_type']=='order.finalized' and row['aggregate_id']==order['id']]
    assert len(receipt)==1 and receipt[0]['status']=='suppressed' and receipt[0]['stored_status']=='suppressed'
    assert 'POS-local catalog line' in receipt[0]['suppressed_reason'] and receipt[0]['synced_at'] is None


def test_owner_receipt_checks_original_sku_and_stock_handoff(setup, monkeypatch):
    client, engine, actor, ids, clock = setup
    _, order, _, payload = sale(client, engine, ids, 'gcash')
    monkeypatch.setattr(sync, 'SessionLocal', lambda: Session(engine))
    monkeypatch.setattr(sync, 'datetime', after_hours.datetime)
    for flag in ('POS_CATEGORY_EVIDENCE_ENABLED', 'POS_CATEGORY_OWNER_CHECK_ENABLED'):
        monkeypatch.setenv(flag, 'true')
    keys = ('catalog_item_id', 'external_sku_id', 'external_menu_item_id', 'item_name_snapshot',
            'prep_station', 'sku_code', 'inventory_variant_id', 'inventory_menu_item_id')
    items = [{k: line[k] for k in keys} | {'category':'chiller'} for line in payload['lines']]

    def bind(rows):
        raw = json.dumps(dict(revision='fictional', first_day=SALE_DAY, last_day=SALE_DAY, items=rows))
        monkeypatch.setenv('POS_CATEGORY_MAP_JSON', raw)
        monkeypatch.setenv('POS_CATEGORY_MAP_SHA256', sha256(raw.encode()).hexdigest())

    def check(hold=None):
        response = client.get('/sync/category-check')
        assert response.status_code == 200, response.text
        assert 'FIX-' not in response.text and 'sku_code' not in response.text
        result = response.json()
        if hold:
            assert result['holds'] == {hold: 1}
            assert result['receipts'] == {'chiller':None, 'ice_cream':None}
        else:
            assert result['holds'] == {}
            assert result['receipts']['chiller'] == {'gcash':1}

    bind(items)
    assert client.get('/sync/category-check').status_code == 403
    actor['role'] = 'owner'
    check('check_inventory_sync')
    with Session(engine) as db:
        stock = db.query(SyncOutboxEvent).filter_by(event_type='inventory.sale_completed').one()
        stock.status, stock.synced_at = 'synced', SALE_DAY+'T23:56:00'
        original = stock.payload_json
        db.commit()
        check()
        for field in ('sku_code', 'inventory_variant_id', 'external_sku_id'):
            bind([dict(items[0], category='ice_cream', **{field:items[1][field]}), *items[1:]])
            check('review_duplicate_sku_mapping')
        bind([dict(items[0], inventory_variant_id='wrong'), *items[1:]])
        check('review_sale_sku_and_variant')
        bind(items)
        for field, value in [('quantity', 1), ('external_product_id', 'wrong')]:
            bad = json.loads(original)
            bad['lines'][0][field] = value
            stock.payload_json = json.dumps(bad)
            db.commit()
            check('check_inventory_sku_and_quantity')
        stock.payload_json = original
        final = db.query(SyncOutboxEvent).filter_by(event_type='order.finalized').one()
        status, snapshot = final.status, final.payload_json
        final.status = 'suppressed'
        db.commit()
        check('check_accounting_order_delivery')
        final.status = status
        changed = json.loads(snapshot)
        changed['lines'][0]['line_total'] += 1
        final.payload_json = json.dumps(changed)
        db.commit()
        check('check_sale_line')
        final.payload_json = snapshot
        db.commit()
        kwargs = dict(aggregate_type='order', aggregate_id=order['id'], event_type='order.finalized')
        event = pos_service.create_outbox_event(db, **kwargs, payload=payload)
        modified = json.loads(event.payload_json)
        modified['lines'][0]['sku_code'] = 'wrong'
        with pytest.raises(ValueError, match='Finalized sale evidence'):
            pos_service.create_outbox_event(db, **kwargs, payload=modified)
        assert json.loads(event.payload_json) == payload
        db.commit()
        check()
        pos_service.create_outbox_event(db, **kwargs, payload=payload, idempotency_key='extra-final')
        db.commit()
        check('check_sale_and_inventory_events')
        pos_service.create_outbox_event(db, aggregate_type='order', aggregate_id=order['id'],
                                        event_type='inventory.sale_voided', payload={})
        db.commit()
        check('review_sale_reversal')
