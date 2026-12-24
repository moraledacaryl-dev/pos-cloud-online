"""Synthetic recovery compatibility of old runtime plus one reviewed additive migration."""
import os,subprocess,sys
from pathlib import Path
from uuid import uuid4
from decimal import Decimal
from sqlalchemy import text
from app.db.database import SessionLocal
from app.models.entities import User,Outlet,Register,RegisterSession,CatalogItem,PosOrder,PosOrderPayment,SyncOutboxEvent
from app.schemas.common import OrderCreate,OrderPayPayload,OrderPaymentCreate
from app.services.pos_service import create_order,pay_order,get_order,today_iso

root=Path(__file__).resolve().parent
migration=root/'alembic/versions/0016_breakfast_reservation.py'
assert migration.is_file()

def migrate(rev,success=True):
    r=subprocess.run([sys.executable,'-m','alembic','upgrade',rev],cwd=root,env=os.environ.copy(),capture_output=True,text=True)
    assert (r.returncode==0)==success,(rev,r.stderr[-1000:])
    return r.stderr

def order(db,sid,meal):
    return create_order(db,OrderCreate(register_session_id=sid,client_request_id=str(uuid4()),lines=[{'catalog_item_id':meal,'quantity':1}]),user_id=1)

def pay(db,o):
    return pay_order(db,o['id'],OrderPayPayload(payments=[OrderPaymentCreate(tender_type='cash',amount_applied=o['total_amount'],amount_received=o['total_amount'],accounting_financial_account_id=1)]),user_id=1)

migrate('0015_order_create_idempotency')
with SessionLocal() as db:
    db.add(User(id=1,username='synthetic-cashier',hashed_password='synthetic-not-a-real-credential',role='cashier',is_active=True));db.flush()
    outlet=Outlet(code='OLD',name='Synthetic old runtime',is_active=True);db.add(outlet);db.flush()
    reg=Register(outlet_id=outlet.id,code='OLD',name='Synthetic drawer',accounting_financial_account_id=1,is_active=True);db.add(reg);db.flush()
    session=RegisterSession(register_id=reg.id,session_code='OLD',business_date=today_iso(),status='open');db.add(session)
    item=CatalogItem(menu_item_name='Synthetic normal item',display_name='Synthetic normal item',category_name='Meals',module_slug='restaurant',prep_station='kitchen',price=Decimal('100.50'),sku_code='OLD-ITEM',is_active=True,is_available=True);db.add(item);db.commit();sid=session.id;meal=item.id
    first=pay(db,order(db,sid,meal));assert first['status']=='paid' and first['total_amount']==Decimal('100.50')
    f_id=first['id'];before_order=tuple(db.execute(text('SELECT order_uuid,order_no,status,total_amount,paid_amount FROM pos_orders WHERE id=:id'),{'id':f_id}).one());before_payment=tuple(db.execute(text('SELECT tender_type,amount_applied,amount_received FROM pos_order_payments WHERE order_id=:id'),{'id':f_id}).one())
migrate('0016_breakfast_reservation')
# Demonstrate actual old-only schema migration failure (synthetic DB). Restore the reviewed compatibility file immediately.
tmp=migration.with_suffix('.disabled');migration.rename(tmp)
try:
    error=migrate('head',False);assert '0016_breakfast_reservation' in error and ('locate revision' in error or 'ResolutionError' in error),error[-1000:]
finally:tmp.rename(migration)
# Compatibility commit: old app + exact additive migration. Upgrade head is no-op at0016.
migrate('head')
with SessionLocal() as db:
    assert db.execute(text('SELECT version_num FROM alembic_version')).scalar_one()=='0016_breakfast_reservation'
    assert tuple(db.execute(text('SELECT order_uuid,order_no,status,total_amount,paid_amount FROM pos_orders WHERE id=:id'),{'id':f_id}).one())==before_order
    assert tuple(db.execute(text('SELECT tender_type,amount_applied,amount_received FROM pos_order_payments WHERE order_id=:id'),{'id':f_id}).one())==before_payment
    assert tuple(db.execute(text('SELECT breakfast_reservation_id,breakfast_booking_key FROM pos_orders WHERE id=:id'),{'id':f_id}).one())==(None,None)
    old=get_order(db,f_id);assert old['total_amount']==Decimal('100.50') and old['status']=='paid'
    second=pay(db,order(db,sid,meal));assert second['total_amount']==Decimal('100.50') and second['status']=='paid'
    assert db.query(PosOrder).count()==2 and db.query(PosOrderPayment).count()==2
    assert db.execute(text('SELECT COUNT(*) FROM pos_orders WHERE breakfast_reservation_id IS NOT NULL OR breakfast_booking_key IS NOT NULL')).scalar_one()==0
    assert db.query(SyncOutboxEvent).filter_by(event_type='breakfast.redemption.link').count()==0
print('PASS old-only cannot find schema0016, compatible old runtime+one additive revision starts at0016 and handles normal old/new synthetic paid orders; legacy values preserved, no breakfast evidence.')
