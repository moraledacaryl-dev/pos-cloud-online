import os,subprocess,sys,uuid
from sqlalchemy import text
from app.db.database import SessionLocal
assert os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('ENVIRONMENT')=='test'
assert os.environ.get('DATABASE_URL')=='postgresql+psycopg://pos:pos@127.0.0.1:5432/pos_breakfast_compat_ci'
def migrate():
    subprocess.run([sys.executable,'-m','alembic','upgrade','head'],check=True)
from decimal import Decimal
from app.models.entities import Outlet,Register,RegisterSession,CatalogItem,User,PosOrder,PosOrderLine,PosOrderPayment,CashMovement,SyncOutboxEvent
from app.schemas.common import OrderPayPayload,OrderPaymentCreate
from app.services.breakfast_orders import BreakfastCreate,create_breakfast_order
from app.services.pos_service import today_iso,pay_order,get_order
def gateway(path,body):
    quote=Decimal(body['expected_additional_price'])
    choices=[{**c,'base_price':format(Decimal('0.00') if c['charge_kind']=='included' else quote,'f')} for c in body['choices']]
    return {'reservation_id':body['client_request_id'],'booking_id':body['booking_id'],'booking_key':'fixture:1','room_name':'DEMO','service_date':body['service_date'],'choices':choices,'extras':body['extras'],'base_total':format(sum((Decimal(c['base_price']) for c in choices),Decimal('0.00')),'f'),'additional_price_snapshot':format(quote,'f'),'state':'reserved'}
with SessionLocal() as db:
    db.add(User(id=21,username='fictional-cashier',hashed_password='fixture-only-no-real-access',role='cashier'))
    outlet=Outlet(code='DEMO',name='Synthetic fixture',is_active=True);db.add(outlet);db.flush()
    reg=Register(outlet_id=outlet.id,code='DEMO-R',name='Synthetic register',accounting_financial_account_id=1,is_active=True);db.add(reg);db.flush()
    sess=RegisterSession(register_id=reg.id,session_code='DEMO-S',business_date=today_iso(),status='open');db.add(sess)
    meal=CatalogItem(menu_item_name='Pancake',display_name='Pancake',category_name='All-Day Breakfast',module_slug='restaurant',prep_station='kitchen',price=115,sku_code='DEMO-1');db.add(meal);db.commit()
    payload=BreakfastCreate(client_request_id=str(uuid.uuid4()),register_session_id=sess.id,booking_id=1,service_date=today_iso(),expected_additional_price='200.00',choices=[{'guest_slot':1,'charge_kind':'additional','catalog_item_id':meal.id}])
    original=create_breakfast_order(db,payload,21,gateway=gateway)
    oid=original['id']
    paid=pay_order(db,oid,OrderPayPayload(payments=[OrderPaymentCreate(tender_type='cash',amount_applied=200,amount_received=200,accounting_financial_account_id=1)]),user_id=21)
    assert paid['status']=='paid' and Decimal(str(paid['total_amount']))==200
    counts={m.__name__:db.query(m).count() for m in (PosOrder,PosOrderLine,PosOrderPayment,CashMovement,SyncOutboxEvent)}
    original_digest=db.get(PosOrder,oid).creation_payload_digest
migrate()
with SessionLocal() as db:
    assert db.execute(text("SELECT version_num FROM alembic_version")).scalar_one()=='0017_breakfast_drink_task'
    assert db.execute(text("SELECT COUNT(*) FROM breakfast_drink_tasks")).scalar_one()==0
    order=get_order(db,oid)
    assert order['status']=='paid' and Decimal(str(order['total_amount']))==200
    assert db.get(PosOrder,oid).creation_payload_digest==original_digest
    assert create_breakfast_order(db,payload,21,gateway=gateway)['id']==oid
    assert counts=={m.__name__:db.query(m).count() for m in (PosOrder,PosOrderLine,PosOrderPayment,CashMovement,SyncOutboxEvent)}
print('OLD POS RUNTIME + ADDITIVE MIGRATION: POPULATED PAID ORDER, ORIGINAL IDENTITY AND REPLAY PASS')
