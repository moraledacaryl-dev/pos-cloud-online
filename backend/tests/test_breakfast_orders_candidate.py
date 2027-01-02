import json
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.database import Base
from app.models.entities import (
    CashMovement,
    CatalogItem,
    InHouseBookingSnapshot,
    Outlet,
    PosOrder,
    PosOrderPayment,
    Register,
    RegisterSession,
    RoomChargePosting,
    SyncOutboxEvent,
)
from app.schemas.common import OrderCreate, OrderLineCreate, OrderPaymentCreate, OrderPayPayload, OrderUpdate
from app.services.breakfast_orders import BreakfastCreate, BreakfastUnavailable, config, create_breakfast_order, run_link_outbox
from app.services.inventory_integration import enqueue_inventory_event
from app.services.pos_service import create_order, pay_order, today_iso, update_order


@pytest.fixture
def setup():
    engine=create_engine('sqlite:///:memory:');Base.metadata.create_all(engine)
    with Session(engine) as db:
        outlet=Outlet(code='B',name='Breakfast fixture',is_active=True)
        db.add(outlet);db.flush()
        reg=Register(outlet_id=outlet.id,code='B1',name='Breakfast register',accounting_financial_account_id=1,is_active=True)
        db.add(reg);db.flush()
        sess=RegisterSession(register_id=reg.id,session_code='FIXTURE',business_date=today_iso(),status='open')
        db.add(sess)
        meal=CatalogItem(menu_item_name='Pancake',display_name='Pancake',category_name='All-Day Breakfast',module_slug='restaurant',prep_station='kitchen',price=Decimal('350'),sku_code='BF1',modifier_groups_json=json.dumps([{'id':'upgrade','mode':'single','options':[{'label':'Bacon','price_delta':'55'}]}]))
        extra=CatalogItem(menu_item_name='Coffee',display_name='Coffee',category_name='Drinks',prep_station='bar',price=Decimal('90'),sku_code='COF1')
        db.add_all([meal,extra]);db.commit();yield db,sess.id,meal.id,extra.id
    engine.dispose()

def gateway(path,body):
    if path=='reserve':
        price=Decimal(body['expected_additional_price'] or '200.00')
        ch=[{**x,'base_price':format(Decimal('0.00') if x['charge_kind']=='included' else price,'f')} for x in body['choices']]
        return {'reservation_id':body['client_request_id'],'booking_id':body['booking_id'],'service_date':body['service_date'],'choices':ch,'extras':body['extras'],'base_total':format(sum((Decimal(x['base_price']) for x in ch),Decimal('0.00')),'f'),'additional_price_snapshot':format(price,'f'),'booking_key':'accounting:7','room_name':'Room 101','state':'reserved'}
    return {'state':'linked','pos_order_uuid':body['pos_order_uuid']}

def build(sid,meal,extra=None,*,included_only=False,quote='200.00'):
    ch=[{'guest_slot':1,'charge_kind':'included','catalog_item_id':meal,'note':'No butter'}]
    if not included_only: ch.append({'guest_slot':3,'charge_kind':'additional','catalog_item_id':meal,'note':'No sugar','modifiers':[{'id':'upgrade','labels':['Bacon']}]})
    return BreakfastCreate(client_request_id=str(uuid.uuid4()),register_session_id=sid,booking_id=7,service_date=today_iso(),expected_additional_price=quote,choices=ch,extras=[{'catalog_item_id':extra,'quantity':1}] if extra else [])

def test_included_and_additional_plus_extra_exact_prices_and_pos_only(setup):
    db,sid,meal,extra=setup;p=build(sid,meal,extra)
    o=create_breakfast_order(db,p,21,gateway=gateway)
    assert o['total_amount']==Decimal('345')
    assert [x['unit_price'] for x in o['lines']]==[Decimal('0'),Decimal('255'),Decimal('90')]
    assert 'Guest 1' in o['lines'][0]['note'] and 'No butter' in o['lines'][0]['note']
    assert 'Guest 3' in o['lines'][1]['note'] and 'No sugar' in o['lines'][1]['note'] and 'Bacon' in o['lines'][1]['note']
    assert o['breakfast_reservation_id']==p.client_request_id
    assert db.query(PosOrder).count()==1 and db.query(PosOrderPayment).count()==0
    assert create_breakfast_order(db,p,21,gateway=gateway)['id']==o['id']
    assert db.query(SyncOutboxEvent).filter_by(event_type='breakfast.redemption.link').count()==1
    assert run_link_outbox(db,gateway=gateway)['synced']==1
    assert run_link_outbox(db,gateway=gateway)['synced']==0
    assert db.query(RoomChargePosting).count()==0 and db.query(CashMovement).count()==0
    with pytest.raises(ValueError,match='fixed by its reservation'):update_order(db,o['id'],OrderUpdate(lines=[OrderLineCreate(catalog_item_id=extra,quantity=1)]),user_id=21)
    db.rollback()
    r=pay_order(db,o['id'],OrderPayPayload(payments=[OrderPaymentCreate(tender_type='cash',amount_applied=345,amount_received=345,accounting_financial_account_id=1)]),user_id=21,commit=False)
    enqueue_inventory_event(db,r,'sale_completed',commit=False);db.commit()
    assert db.query(PosOrderPayment).count()==1 and db.query(CashMovement).count()==1
    assert db.query(SyncOutboxEvent).filter_by(event_type='inventory.sale_completed').count()==1
    assert db.query(SyncOutboxEvent).filter_by(event_type='order.finalized').count()==1

def test_included_only_no_fake_tender_and_single_inventory_reference(setup):
    db,sid,meal,extra=setup;p=build(sid,meal,included_only=True)
    r=create_breakfast_order(db,p,21,gateway=gateway)
    assert r['total_amount']==0 and r['status']=='paid'
    assert db.query(PosOrderPayment).count()==0 and db.query(CashMovement).count()==0 and db.query(RoomChargePosting).count()==0
    assert db.query(SyncOutboxEvent).filter_by(event_type='inventory.sale_completed').count()==1
    assert db.query(SyncOutboxEvent).filter_by(event_type='order.finalized').count()==1
    assert create_breakfast_order(db,p,21,gateway=gateway)['id']==r['id']
    assert db.query(SyncOutboxEvent).filter_by(event_type='inventory.sale_completed').count()==1

def test_normal_api_cannot_use_canonical_price_or_food_in_extras(setup):
    db,sid,meal,extra=setup
    with pytest.raises(ValueError,match='Accounting-authorized'):create_order(db,OrderCreate(register_session_id=sid,source_channel='canonical_breakfast',lines=[OrderLineCreate(catalog_item_id=meal,unit_price=0)]),user_id=21)
    p=build(sid,meal,meal)
    with pytest.raises(ValueError,match='guest slot'):create_breakfast_order(db,p,21,gateway=gateway)
    assert db.query(PosOrder).count()==0

def test_disabled_and_same_booking_room_charge_guard(setup,monkeypatch):
    db,sid,meal,extra=setup
    monkeypatch.delenv('ACCOUNTING_POS_BREAKFAST_KEY',raising=False)
    with pytest.raises(BreakfastUnavailable):config()
    p=build(sid,meal);r=create_breakfast_order(db,p,21,gateway=gateway)
    wrong=InHouseBookingSnapshot(stay_date=today_iso(),room_number='999',guest_name='Other',source='accounting_booking_sync',beds24_booking_id='accounting:99',is_active=True)
    db.add(wrong);db.commit()
    with pytest.raises(ValueError,match='same verified booking'):
        pay_order(db,r['id'],OrderPayPayload(payments=[OrderPaymentCreate(tender_type='room_charge',amount_applied=255,room_charge_booking_snapshot_id=wrong.id)]),user_id=21)
    db.rollback();assert db.query(PosOrderPayment).count()==0 and db.query(RoomChargePosting).count()==0

def test_served_breakfast_void_fail_closed_and_linked_missing_local_order(setup):
    from app.services.pos_service import void_order
    db,sid,meal,extra=setup
    p=build(sid,meal,included_only=True)
    def linked(path,body):return {**gateway(path,body),'state':'linked'}
    with pytest.raises(BreakfastUnavailable,match='already has'):create_breakfast_order(db,p,21,gateway=linked)
    db.rollback()
    r=create_breakfast_order(db,p,21,gateway=gateway)
    row=db.get(PosOrder,r['id']);row.lines[0].kitchen_status='served';db.commit()
    with pytest.raises(ValueError,match='Kitchen has started'):void_order(db,row.id,'synthetic correction',user_id=21)
    db.rollback()
    assert db.get(PosOrder,row.id).status=='paid'
    assert db.query(SyncOutboxEvent).filter_by(event_type='inventory.sale_voided').count()==0

def test_populated_breakfast_migration_preserves_old_orders(tmp_path):
    import os
    import sqlite3
    import subprocess
    import sys
    from pathlib import Path
    p=tmp_path/'breakfast-pos.db'; env={**os.environ,'DATABASE_URL':'sqlite:///'+str(p)}
    def migrate(rev):
        subprocess.run([sys.executable,'-m','alembic','upgrade',rev],cwd=Path(__file__).resolve().parents[1],env=env,check=True,capture_output=True)
    migrate('0015_order_create_idempotency')
    with sqlite3.connect(p) as c:
        c.execute("INSERT INTO outlets(id,code,name,is_active) VALUES(1,'BF','Fixture',1)")
        c.execute("INSERT INTO registers(id,outlet_id,code,name,register_type,cash_tender_label,default_order_type,is_active) VALUES(1,1,'BF','Fixture','cashier','Cash','dine_in',1)")
        c.execute("INSERT INTO register_sessions(id,session_code,register_id,business_date,status,opening_float,closing_expected_cash,variance_amount,blind_close) VALUES(1,'BF',1,'2026-12-24','closed',0,100,0,0)")
        c.execute("INSERT INTO pos_orders(id,order_uuid,order_no,register_session_id,register_id,business_date,order_type,status,kitchen_status,subtotal_amount,discount_amount,tax_amount,service_charge_amount,total_amount,paid_amount,balance_due,synced_to_accounting) VALUES(1,'legacy-order','ORD-1',1,1,'2026-12-24','dine_in','paid','served',100,0,0,0,100,100,0,0)")
        c.execute("INSERT INTO pos_order_payments(id,order_id,tender_type,amount_applied,amount_received,change_given,is_cash) VALUES(1,1,'cash',100,100,0,1)")
        before_columns=[row[1] for row in c.execute('PRAGMA table_info(pos_orders)')]
        before=c.execute('SELECT * FROM pos_orders').fetchall()
        payments=c.execute('SELECT * FROM pos_order_payments').fetchall()
    migrate('head')
    with sqlite3.connect(p) as c:
        # Compare original named fields, independent of the order of additive migrations.
        assert c.execute('SELECT '+','.join(before_columns)+' FROM pos_orders').fetchall()==before
        assert c.execute('SELECT creation_modifier_presence FROM pos_orders').fetchall()==[(None,)]
        assert c.execute('SELECT breakfast_reservation_id,breakfast_booking_key FROM pos_orders').fetchall()==[(None,None)]
        assert c.execute('SELECT * FROM pos_order_payments').fetchall()==payments
        assert c.execute('SELECT version_num FROM alembic_version').fetchone()[0]=='0019_pos_modifier_evidence'
        assert c.execute('SELECT COUNT(*) FROM breakfast_drink_tasks').fetchone()[0]==0

def test_breakfast_same_booking_charge_once_and_reject_override(setup):
    db,sid,meal,extra=setup
    p=build(sid,meal);r=create_breakfast_order(db,p,21,gateway=gateway)
    snap=InHouseBookingSnapshot(stay_date=today_iso(),room_number='101',guest_name='Fixture',source='accounting_booking_sync',beds24_booking_id='accounting:7',is_active=True)
    db.add(snap);db.commit()
    def tender(**kwargs):
        return OrderPayPayload(payments=[OrderPaymentCreate(tender_type='room_charge',amount_applied=255,room_charge_booking_snapshot_id=snap.id,**kwargs)])
    with pytest.raises(ValueError,match='cannot override'):
        pay_order(db,r['id'],tender(room_charge_beds24_booking_id='999'),user_id=21)
    db.rollback()
    result=pay_order(db,r['id'],tender(),user_id=21,commit=False)
    enqueue_inventory_event(db,result,'sale_completed',commit=False);db.commit()
    assert db.query(RoomChargePosting).count()==1 and db.query(PosOrderPayment).count()==1
    assert db.query(CashMovement).count()==0
    assert db.query(RoomChargePosting).first().beds24_booking_id=='accounting:7'
    assert db.query(SyncOutboxEvent).filter_by(event_type='inventory.sale_completed').count()==1

def test_kitchen_and_bar_guest_notes_without_booking_identity_or_prices(setup):
    from app.schemas.common import KitchenLineStatusPayload
    from app.services.pos_service import list_kitchen_lines, update_kitchen_line_status
    db,sid,meal,extra=setup
    p=build(sid,meal,extra);create_breakfast_order(db,p,21,gateway=gateway)
    food=list_kitchen_lines(db,'kitchen');drinks=list_kitchen_lines(db,'bar')
    assert len(food)==2 and len(drinks)==1 and all(x['is_room_breakfast'] for x in food+drinks)
    assert all(x['table_label']=='Room 101' and x['guest_name'] is None for x in food+drinks)
    assert all(not {'unit_price','breakfast_booking_key','breakfast_reservation_id','booking_id','payment'}&set(x) for x in food+drinks)
    assert 'Guest 1 · No butter'==food[0]['note']
    assert food[1]['note']=='Guest 3 · Upgrades: Bacon · No sugar'
    assert drinks[0]['note']=='Breakfast add-on'
    with pytest.raises(ValueError,match='original ticket'):
        update_kitchen_line_status(db,food[0]['line_id'],KitchenLineStatusPayload(kitchen_status='acknowledged',note='Replace'),user_id=21)
    db.rollback()
    assert list_kitchen_lines(db,'kitchen')[0]['note']=='Guest 1 · No butter'
    assert db.query(SyncOutboxEvent).filter_by(event_type='inventory.sale_completed').count()==0


def test_dynamic_owner_price_and_snapshot_tamper_rejected(setup):
    db,sid,meal,extra=setup
    p=build(sid,meal,extra,quote='235.50')
    def tamper(path,body):
        answer=gateway(path,body)
        if path=='reserve':answer['choices'][1]['base_price']='200.00'
        return answer
    with pytest.raises(BreakfastUnavailable,match='could not be verified'):
        create_breakfast_order(db,p,21,gateway=tamper)
    db.rollback();assert db.query(PosOrder).count()==0
    o=create_breakfast_order(db,p,21,gateway=gateway)
    assert o['total_amount']==Decimal('380.50')
    assert [x['unit_price'] for x in o['lines']]==[Decimal('0'),Decimal('290.50'),Decimal('90')]
    assert create_breakfast_order(db,p,21,gateway=gateway)['id']==o['id']
    assert db.query(PosOrder).count()==1 and db.query(PosOrderPayment).count()==0


@pytest.mark.parametrize('tender', ['gcash','card','bank_transfer'])
def test_breakfast_online_tender_requires_reference_and_settles_once(setup,tender):
    db,sid,meal,extra=setup;p=build(sid,meal,quote='235.50')
    o=create_breakfast_order(db,p,21,gateway=gateway);total=o['total_amount']
    def payload(ref):return OrderPayPayload(payments=[OrderPaymentCreate(tender_type=tender,amount_applied=total,accounting_financial_account_id=2,reference_no=ref)])
    with pytest.raises(ValueError):pay_order(db,o['id'],payload(None),user_id=21)
    db.rollback();assert db.query(PosOrderPayment).count()==0
    paid=pay_order(db,o['id'],payload('SYNTHETIC-REF'),user_id=21,commit=False)
    enqueue_inventory_event(db,paid,'sale_completed',commit=False);db.commit()
    assert paid['status']=='paid' and db.query(PosOrderPayment).count()==1 and db.query(CashMovement).count()==0
    assert db.query(SyncOutboxEvent).filter_by(event_type='inventory.sale_completed').count()==1
    assert db.query(SyncOutboxEvent).filter_by(event_type='order.finalized').count()==1
    with pytest.raises(ValueError,match='cannot be paid'):pay_order(db,o['id'],payload('SYNTHETIC-REF'),user_id=21)
    db.rollback();assert db.query(PosOrderPayment).count()==1


def test_http_stale_quote_conflict_translated_to_safe_expected_error(monkeypatch):
    from app.services import breakfast_orders
    class Response:
        status_code=409
        def json(self):return {'detail':{'code':'breakfast_quote_changed','message':'Synthetic no reservation'}}
    class Client:
        def __init__(self,*a,**kw):pass
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def request(self,*a,**kw):return Response()
    monkeypatch.setattr(breakfast_orders,'config',lambda:('http://127.0.0.1:8000','synthetic-key'))
    monkeypatch.setattr(breakfast_orders.httpx,'Client',Client)
    with pytest.raises(breakfast_orders.BreakfastQuoteChanged,match='No reservation was created'):
        breakfast_orders.call('reserve',{})


def test_exact_live_all_day_breakfast_category_not_fuzzy(setup):
    from app.services.breakfast_orders import list_choices
    db,sid,meal,extra=setup
    eligible=db.get(CatalogItem,meal);assert eligible.category_name=='All-Day Breakfast' and eligible.module_slug=='restaurant'
    assert next(row for row in list_choices(db) if row['catalog_item_id']==meal)['breakfast'] is True
    other=CatalogItem(menu_item_name='Breakfast special unrelated',display_name='Breakfast special unrelated',category_name='Breakfast Specials',module_slug='restaurant',prep_station='kitchen',price=Decimal('115'),sku_code='UNRELATED')
    db.add(other);db.commit()
    assert next(row for row in list_choices(db) if row['catalog_item_id']==other.id)['breakfast'] is False
    with pytest.raises(ValueError,match='verified Breakfast menu item'):
        create_breakfast_order(db,build(sid,other.id,included_only=True),21,gateway=gateway)
    db.rollback();assert db.query(PosOrder).count()==0
    assert create_breakfast_order(db,build(sid,meal,included_only=True),21,gateway=gateway)['total_amount']==0

def test_actual_included_drink_tasks_are_non_sale_and_idempotent(setup,monkeypatch):
    from types import SimpleNamespace

    from app.models.entities import BreakfastDrinkTask, PosOrderLine
    from app.services import breakfast_preparation as prep
    db,sid,meal,extra=setup
    monkeypatch.setenv('POS_BREAKFAST_PRESELECTION_ENABLED','true')
    monkeypatch.setenv('POS_BREAKFAST_DRINK_STATION','cafe')
    p=build(sid,meal,extra)
    with pytest.raises(ValueError,match='included drink'):create_breakfast_order(db,p,21,gateway=gateway)
    db.rollback()
    p.choices[0].drink_choice='brewed_coffee'
    p.choices[1].drink_choice='sikwate'
    result=create_breakfast_order(db,p,21,gateway=gateway)
    assert result['total_amount']==345
    assert db.query(PosOrderLine).count()==3
    assert db.query(BreakfastDrinkTask).count()==2
    assert create_breakfast_order(db,p,21,gateway=gateway)['id']==result['id']
    assert db.query(BreakfastDrinkTask).count()==2
    assert db.query(PosOrderPayment).count()==0 and db.query(CashMovement).count()==0
    cook=SimpleNamespace(role='kitchen',id=5)
    cafe=SimpleNamespace(role='barista',id=6)
    assert prep.tasks(db,cook)==[]
    tasks=prep.tasks(db,cafe)
    assert {t['drink_name'] for t in tasks}=={'Brewed coffee','Sikwate'}
    with pytest.raises(PermissionError):prep.transition(db,tasks[0]['id'],'in_progress',cook)
    assert prep.transition(db,tasks[0]['id'],'in_progress',cafe)=={'status':'in_progress'}
    assert prep.transition(db,tasks[0]['id'],'in_progress',cafe)=={'status':'in_progress'}
    with pytest.raises(ValueError):prep.transition(db,tasks[0]['id'],'served',cafe)
    db.rollback()
    assert prep.transition(db,tasks[0]['id'],'ready',cafe)=={'status':'ready'}
    assert prep.transition(db,tasks[0]['id'],'served',cafe)=={'status':'served'}
    assert db.query(PosOrderLine).count()==3 and db.query(PosOrderPayment).count()==0


def test_named_reception_saves_only_included_plans_and_replays(setup, monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException
    from pydantic import ValidationError

    from app.api import reception_breakfast
    from app.models.entities import AuditLog, BreakfastDrinkTask, User
    from app.models.staff_identity import PosUserStaffLink, StaffIdentity

    db, sid, meal, extra = setup
    session = db.get(RegisterSession, sid)
    session.shift_name = 'Fixture breakfast shift'
    actor = User(username='fictional-reception', role='staff', hashed_password='fixture-only', is_active=True)
    identity = StaffIdentity(source_staff_id=600, employee_code='FIX-REC', display_name='Fixture Reception', is_active=True)
    opener = User(username='fictional-breakfast-manager', role='manager', hashed_password='fixture-only', is_active=True)
    db.add_all([actor, identity, opener])
    db.flush()
    session.opened_by_user_id = opener.id
    db.add(PosUserStaffLink(user_id=actor.id, staff_identity_id=identity.id))
    db.commit()
    named = SimpleNamespace(id=actor.id, role='staff', is_active=True, must_change_password=False)
    monkeypatch.delenv('POS_RECEPTION_BREAKFAST_ENABLED', raising=False)
    with pytest.raises(HTTPException) as denied:
        reception_breakfast.read_plans(db, named)
    assert denied.value.status_code == 403
    monkeypatch.setenv('POS_RECEPTION_BREAKFAST_ENABLED', 'true')
    monkeypatch.setenv('POS_RECEPTION_BREAKFAST_USER_IDS', json.dumps([actor.id]))
    monkeypatch.setenv('POS_RECEPTION_BREAKFAST_REGISTER_ID', str(session.register_id))
    monkeypatch.setenv('POS_BREAKFAST_PRESELECTION_ENABLED', 'true')
    monkeypatch.setenv('POS_BREAKFAST_DRINK_STATION', 'cafe')

    reservations = {}
    def fake_gateway(path, body=None):
        if path.startswith('allowances/'):
            return [{'confirmed': True, 'service_date': today_iso(), 'booking_id': 7,
                     'room_name': 'Fixture Room', 'included_count': 1, 'additional_price': '200',
                     'guest_name': 'Not returned', 'plans': [
                         {'guest_slot': 1, 'revision': 2, 'catalog_item_id': meal, 'meal_name': 'Fixture pancake',
                          'drink_choice': 'sikwate', 'note': 'Fixture note',
                          'status': 'reserved' if reservations else 'planned'},
                         {'guest_slot': 2, 'revision': 1, 'catalog_item_id': extra, 'meal_name': 'Additional',
                          'drink_choice': 'sikwate', 'note': '', 'status': 'planned'}]}]
        request_id = body['client_request_id']
        if request_id in reservations:
            assert reservations[request_id] == body
        elif reservations:
            raise ValueError('Slot already reserved')
        else:
            reservations[request_id] = body
        return gateway(path, body)

    monkeypatch.setattr(reception_breakfast, 'call', fake_gateway)
    # Unattributed opening must never expose or send guest work.
    session.opened_by_user_id = None
    db.commit()
    with pytest.raises(HTTPException) as unavailable:
        reception_breakfast.read_plans(db, named)
    assert unavailable.value.status_code == 409
    session.opened_by_user_id = opener.id
    db.commit()
    listing = reception_breakfast.read_plans(db, named)
    assert listing['session_id'] == sid
    assert listing['rooms'] == [{'booking_id': 7, 'room_name': 'Fixture Room', 'plans': [
        {'guest_slot': 1, 'revision': 2, 'meal_name': 'Fixture pancake',
         'drink_choice': 'sikwate', 'status': 'planned'}]}]
    raw = {'client_request_id': str(uuid.uuid4()), 'booking_id': 7, 'service_date': today_iso(),
           'expected_session_id': sid,
           'choices': [{'guest_slot': 1, 'revision': 2}]}
    with pytest.raises(ValidationError):
        reception_breakfast.SendPlans.model_validate({**raw, 'register_session_id': sid})
    with pytest.raises(ValidationError):
        reception_breakfast.SendPlans.model_validate({**raw, 'choices': [{'guest_slot': 1, 'revision': 2, 'price': 5}]})
    for invalid in ({**raw, 'choices': [{'guest_slot': 2, 'revision': 1}]},
                    {**raw, 'choices': [{'guest_slot': 1, 'revision': 1}]}):
        with pytest.raises(HTTPException) as stale:
            reception_breakfast.send_plans(reception_breakfast.SendPlans.model_validate(invalid), db, named)
        assert stale.value.status_code == 409
    assert not reservations
    payload = reception_breakfast.SendPlans.model_validate(raw)
    result = reception_breakfast.send_plans(payload, db, named)
    assert result['status'] == 'sent'
    order = db.query(PosOrder).one()
    assert order.cashier_user_id == actor.id and order.total_amount == 0
    assert db.query(BreakfastDrinkTask).count() == 1
    assert db.query(AuditLog).filter_by(action='order.created', actor_user_id=actor.id).count() == 1
    assert db.query(PosOrderPayment).count() == db.query(CashMovement).count() == db.query(RoomChargePosting).count() == 0
    assert reception_breakfast.send_plans(payload, db, named) == result
    assert db.query(PosOrder).count() == 1
    assert db.query(SyncOutboxEvent).filter_by(event_type='inventory.sale_completed').count() == 1
    with pytest.raises(HTTPException):
        reception_breakfast.send_plans(reception_breakfast.SendPlans.model_validate({**raw, 'client_request_id': str(uuid.uuid4())}), db, named)
    assert db.query(PosOrder).count() == 1
    # Same-day rollover: even a canonical UUID must not move to the successor drawer session.
    session.status = 'closed'
    db.commit()
    next_session = RegisterSession(register_id=session.register_id, session_code='FIXTURE-NEXT',
        business_date=today_iso(), status='open', shift_name='Fixture second shift', opened_by_user_id=opener.id)
    db.add(next_session)
    db.commit()
    assert reception_breakfast.read_plans(db, named)['session_id'] == next_session.id
    with pytest.raises(HTTPException) as changed:
        reception_breakfast.send_plans(payload, db, named)
    assert changed.value.status_code == 409
    assert db.query(PosOrder).count() == 1
    assert len(reservations) == 1
    named.id = 999
    with pytest.raises(HTTPException) as denied:
        reception_breakfast.read_plans(db, named)
    assert denied.value.status_code == 403
