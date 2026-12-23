import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.database import Base
from app.models.entities import CatalogItem, Outlet, PosOrderLine, Register, RegisterSession
from app.schemas.common import KitchenLineStatusPayload, OrderCreate, OrderUpdate
from app.services.pos_service import create_order, list_kitchen_lines, update_kitchen_line_status, update_order


@pytest.fixture
def sample():
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        outlet=Outlet(code='TEST',name='Synthetic',is_active=True); db.add(outlet); db.flush()
        reg=Register(outlet_id=outlet.id,code='TEST',name='Synthetic',is_active=True,accounting_financial_account_id=1); db.add(reg); db.flush()
        shift=RegisterSession(register_id=reg.id,session_code='TEST',business_date='2026-12-24',status='open'); db.add(shift); db.flush()
        item=CatalogItem(menu_item_name='Audit Pasta',display_name='Audit Pasta',sku_code='TEST',category_name='Demo',module_slug='restaurant',prep_station='kitchen',price='150',tax_rate=0,service_charge_rate=0,is_active=True,is_available=True)
        db.add(item);db.commit()
        payload={'register_session_id':shift.id,'table_label':'Synthetic table','lines':[{'catalog_item_id':item.id,'quantity':2,'unit_price':150,'note':'No onion'}]}
        yield db,payload
    engine.dispose()

@pytest.mark.parametrize('status,ready', [('in_progress',1),('ready',2),('served',2)])
def test_same_saved_cart_preserves_kitchen_identity_and_progress(sample,status,ready):
    db,p=sample
    created=create_order(db,OrderCreate(**p));line=created['lines'][0]['id']
    update_kitchen_line_status(db,line,KitchenLineStatusPayload(kitchen_status='in_progress',ready_quantity=1))
    if status!='in_progress':update_kitchen_line_status(db,line,KitchenLineStatusPayload(kitchen_status=status))
    updated=update_order(db,created['id'],OrderUpdate(lines=p['lines']))
    assert updated['lines'][0]['id']==line
    assert updated['lines'][0]['kitchen_status']==status
    assert float(db.get(PosOrderLine,line).ready_quantity)==ready
    if status=='served':assert list_kitchen_lines(db)==[]

def test_addition_keeps_served_row_and_only_new_item_queues(sample):
    db,p=sample
    created=create_order(db,OrderCreate(**p));line=created['lines'][0]['id']
    update_kitchen_line_status(db,line,KitchenLineStatusPayload(kitchen_status='served'))
    changed=p['lines']+[{**p['lines'][0],'quantity':1,'note':'Add another'}]
    updated=update_order(db,created['id'],OrderUpdate(lines=changed))
    assert updated['lines'][0]['id']==line
    assert updated['lines'][0]['kitchen_status']=='served'
    tickets=list_kitchen_lines(db)
    assert len(tickets)==1 and tickets[0]['note']=='Add another'

def test_started_line_change_requires_visible_escalation(sample):
    db,p=sample
    created=create_order(db,OrderCreate(**p));line=created['lines'][0]['id']
    update_kitchen_line_status(db,line,KitchenLineStatusPayload(kitchen_status='in_progress'))
    changed=[{**p['lines'][0],'note':'Changed instruction'}]
    with pytest.raises(ValueError,match='Kitchen has already acted'):
        update_order(db,created['id'],OrderUpdate(lines=changed))
    db.rollback()
    tickets=list_kitchen_lines(db)
    assert tickets[0]['line_id']==line and tickets[0]['note']=='No onion' and tickets[0]['kitchen_status']=='in_progress'

def test_unstarted_line_remains_editable(sample):
    db,p=sample
    created=create_order(db,OrderCreate(**p));changed=[{**p['lines'][0],'note':'Changed before kitchen started'}]
    updated=update_order(db,created['id'],OrderUpdate(lines=changed))
    assert updated['lines'][0]['note']=='Changed before kitchen started'
    assert updated['lines'][0]['kitchen_status']=='queued'

def test_served_order_can_checkout_once_without_resetting_kitchen(sample):
    from app.models.entities import PosOrderPayment
    from app.schemas.common import OrderPayPayload
    from app.services.pos_service import pay_order
    db,p=sample
    created=create_order(db,OrderCreate(**p)); line=created['lines'][0]['id']
    update_kitchen_line_status(db,line,KitchenLineStatusPayload(kitchen_status='served'))
    update_order(db,created['id'],OrderUpdate(lines=p['lines']))
    payment=OrderPayPayload(payments=[{'tender_type':'cash','amount_applied':300,'amount_received':300}])
    paid=pay_order(db,created['id'],payment)
    assert paid['status']=='paid' and paid['kitchen_status']=='served'
    assert paid['lines'][0]['id']==line and paid['lines'][0]['kitchen_status']=='served'
    with pytest.raises(ValueError):
        pay_order(db,created['id'],payment)
    db.rollback()
    assert db.query(PosOrderPayment).count()==1
    assert list_kitchen_lines(db)==[]


def test_identical_create_request_replays_and_changed_request_conflicts(sample):
    import uuid

    from app.models.entities import PosOrder
    from app.services.pos_service import OrderCreateReplayConflict
    db,p=sample
    p['client_request_id']=str(uuid.uuid4())
    first=create_order(db,OrderCreate(**p))
    db.expire_all()
    second=create_order(db,OrderCreate(**p))
    assert first['id']==second['id'] and second['creation_replayed']
    assert db.query(PosOrder).count()==1
    with pytest.raises(OrderCreateReplayConflict):
        create_order(db,OrderCreate(**{**p,'table_label':'Different table'}))
    with pytest.raises(OrderCreateReplayConflict):
        create_order(db,OrderCreate(**p),user_id=999)
    assert db.query(PosOrder).count()==1


def test_lost_response_replay_after_settlement_and_closed_shift(sample):
    import uuid

    from app.models.entities import PosOrderPayment
    from app.schemas.common import OrderPayPayload
    from app.services.pos_service import pay_order
    db,p=sample
    p['client_request_id']=str(uuid.uuid4())
    first=create_order(db,OrderCreate(**p))
    assert first['status']=='draft'
    payment=OrderPayPayload(payments=[{'tender_type':'cash','amount_applied':300,'amount_received':300}])
    pay_order(db,first['id'],payment)
    db.get(RegisterSession,p['register_session_id']).status='closed'
    db.commit()
    with Session(db.bind) as independent:
        replay=create_order(independent,OrderCreate(**p))
        assert replay['id']==first['id'] and replay['status']=='paid'
        with pytest.raises(ValueError):
            pay_order(independent,replay['id'],payment)
        independent.rollback()
        assert independent.query(PosOrderPayment).count()==1


def test_legacy_create_still_allows_distinct_orders(sample):
    db,p=sample
    assert create_order(db,OrderCreate(**p))['id']!=create_order(db,OrderCreate(**p))['id']


def test_station_filter_does_not_include_other_stations(sample):
    db,p=sample
    first=create_order(db,OrderCreate(**p))
    item=CatalogItem(menu_item_name='Synthetic drink',display_name='Synthetic drink',sku_code='TEST-DRINK',category_name='Demo',module_slug='cafe',prep_station='cafe',price=55,tax_rate=0,service_charge_rate=0,is_active=True,is_available=True)
    db.add(item);db.commit()
    second=create_order(db,OrderCreate(**{**p,'lines':[{'catalog_item_id':item.id,'quantity':1,'unit_price':55}]}))
    assert [x['line_id'] for x in list_kitchen_lines(db,station='cafe')]==[second['lines'][0]['id']]
    assert [x['line_id'] for x in list_kitchen_lines(db,station='kitchen')]==[first['lines'][0]['id']]


def test_cross_register_session_reuse_conflicts_and_blank_key_invalid(sample):
    import uuid

    from app.models.entities import PosOrder
    from app.services.pos_service import OrderCreateReplayConflict
    db,p=sample
    p['client_request_id']=str(uuid.uuid4())
    first=create_order(db,OrderCreate(**p))
    old_shift=db.get(RegisterSession,p['register_session_id'])
    old_shift.status='closed'
    db.flush()
    shift=RegisterSession(register_id=old_shift.register_id,session_code='TEST-OTHER',business_date='2026-12-24',status='open')
    db.add(shift);db.commit()
    with pytest.raises(OrderCreateReplayConflict):
        create_order(db,OrderCreate(**{**p,'register_session_id':shift.id}))
    with pytest.raises(ValueError,match='Invalid order creation'):
        create_order(db,OrderCreate(**{**p,'client_request_id':''}))
    assert db.query(PosOrder).one().id == first['id']


def test_discount_creation_replay_is_actor_bound_and_does_not_reuse_grant(sample):
    import uuid

    from fastapi import HTTPException

    from app.api.orders import add_order
    from app.models.entities import PosOrder, User
    from app.services.approval_guard import protected_payload
    from app.services.approval_service import approve_grant, request_approval
    from app.services.auth_service import hash_password
    db,p=sample
    manager=User(username='testmanager',full_name='Test manager',hashed_password=hash_password('test_password'),role='manager',is_active=True)
    cashier=User(username='testcashier',full_name='Test cashier',hashed_password=hash_password('test_password'),role='cashier',is_active=True)
    other=User(username='testother',full_name='Test other',hashed_password=hash_password('test_password'),role='cashier',is_active=True)
    db.add_all([manager,cashier,other]);db.commit()
    p['client_request_id']=str(uuid.uuid4())
    p['lines'][0]['discount_amount']=10
    with pytest.raises(HTTPException) as denied:
        add_order(OrderCreate(**p),db,cashier)
    assert denied.value.status_code==400 and db.query(PosOrder).count()==0
    grant=request_approval(db,approval_type='discount',entity_type='order',entity_id=None,requested_by_user_id=cashier.id,requested_reason='Synthetic discount',protected_payload=protected_payload(OrderCreate(**p)),commit=False)
    approved=approve_grant(db,grant['id'],manager,commit=False)
    db.commit()
    first=add_order(OrderCreate(**p,approval_grant_uuid=approved['approval_uuid']),db,cashier)
    replay=add_order(OrderCreate(**p),db,cashier)
    assert replay['id']==first['id'] and replay['creation_replayed']
    with pytest.raises(HTTPException) as denied:
        add_order(OrderCreate(**p),db,other)
    assert denied.value.status_code==409
    with pytest.raises(HTTPException) as denied:
        add_order(OrderCreate(**{**p,'client_request_id':str(uuid.uuid4())},approval_grant_uuid=approved['approval_uuid']),db,cashier)
    assert denied.value.status_code==400 and db.query(PosOrder).count()==1
