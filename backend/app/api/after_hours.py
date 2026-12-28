"""Owner-only configuration for a separately gated after-hours POS lane."""
from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime
from decimal import Decimal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.orders import add_order, settle_order
from app.api.system_settings import public_receipt_profile
from app.db.database import get_db
from app.models.entities import CatalogItem, PosOrder, Register, RegisterSession, SystemSetting, User
from app.models.staff_identity import PosUserStaffLink, StaffIdentity
from app.schemas.common import OrderCreate, OrderLineCreate, OrderPaymentCreate, OrderPayPayload
from app.services.after_hours_policy import AfterHoursPolicy, SalePayment, SaleRequest
from app.services.audit_service import write_audit_log
from app.services.pos_service import OrderCreateReplayConflict, find_order_creation_replay, get_order, setting_json, today_iso
from app.services.sync_service import fetch_accounting_financial_accounts

router = APIRouter()
KEY = 'after_hours.sales_policy'


class PolicyUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: str
    policy: AfterHoursPolicy


def owner_only(user=Depends(get_current_user)):
    if user.role != 'owner' or not user.is_active or user.must_change_password:
        raise HTTPException(403, 'Only the owner may configure after-hours sales.')
    return user


def staff_choices(db):
    return db.query(User).join(PosUserStaffLink,PosUserStaffLink.user_id==User.id).join(
        StaffIdentity,StaffIdentity.id==PosUserStaffLink.staff_identity_id).filter(
        User.is_active.is_(True),User.role=='staff',StaffIdentity.is_active.is_(True)).order_by(User.full_name,User.id)


def item_choices(db):
    return db.query(CatalogItem).filter(CatalogItem.is_active.is_(True),CatalogItem.is_available.is_(True),
        CatalogItem.availability_override.is_not(False),CatalogItem.inventory_variant_id.is_not(None),
        CatalogItem.inventory_variant_id!='').order_by(CatalogItem.display_name,CatalogItem.id)


def policy_row(db, *, lock=False):
    query=db.query(SystemSetting).filter_by(key=KEY)
    if lock:
        query=query.with_for_update().populate_existing()
    return query.first()


def parse_policy(row):
    try:
        return AfterHoursPolicy.model_validate_json(row.value_json) if row else AfterHoursPolicy()
    except (ValidationError, ValueError) as exc:
        raise HTTPException(409,'After-hours settings are invalid; owner review required.') from exc


def revision(row):
    return hashlib.sha256((row.value_json if row else '').encode()).hexdigest()


def runtime_enabled():
    return os.getenv('POS_AFTER_HOURS_ENABLED')=='true'


@router.get('/settings')
def settings_view(db:Session=Depends(get_db),user=Depends(owner_only)):
    row=policy_row(db)
    return {'policy':parse_policy(row).model_dump(mode='json'),'revision':revision(row),
        'runtime_enabled':runtime_enabled(),
        'users':[{'id':u.id,'name':u.full_name or u.username} for u in staff_choices(db).all()],
        'items':[{'id':i.id,'name':i.display_name,'category':i.category_name} for i in item_choices(db).all()],
        'registers':[{'id':r.id,'name':r.name} for r in db.query(Register).filter_by(is_active=True).all()],
        'sessions':[{'id':s.id,'register_id':s.register_id,'name':s.session_code,'shift':s.shift_name}
                    for s in db.query(RegisterSession).filter_by(status='open',business_date=today_iso()).all()]}


@router.put('/settings')
async def save_settings(payload:PolicyUpdate,db:Session=Depends(get_db),user=Depends(owner_only)):
    policy=payload.policy
    if policy.enabled and not runtime_enabled():
        raise HTTPException(409,'After-hours runtime is held off. Save a disabled configuration.')
    # Resolve active Accounting destinations before acquiring the settings write
    # lock; a failure cannot silently accept an unverified account mapping.
    if policy.tender_accounts:
        try:
            account_rows=await fetch_accounting_financial_accounts(db)
        except (ValueError,httpx.RequestError):
            raise HTTPException(503,'Accounting receiving accounts could not be verified.') from None
        accounts={row.get('id'):row for row in account_rows if isinstance(row,dict)}
        for tender,ident in policy.tender_accounts.items():
            row=accounts.get(ident)
            kinds={'cash':{'cash_drawer'},'gcash':{'ewallet','e_wallet'},
                   'card':{'bank'},'bank_transfer':{'bank'}}[tender]
            if (not row or row.get('is_active') is not True or row.get('currency')!='PHP'
                    or row.get('account_type') not in kinds):
                raise HTTPException(422,'A selected receiving account is not valid for its tender.')
    row=policy_row(db,lock=True)
    if revision(row)!=payload.expected_revision:
        raise HTTPException(409,'Settings changed. Reload before saving.')
    before=parse_policy(row).model_dump(mode='json')
    if set(policy.user_ids)-{u.id for u in staff_choices(db).all()}:
        raise HTTPException(422,'Select currently active, individually linked login-only employees.')
    if set(policy.item_ids)-{i.id for i in item_choices(db).all()}:
        raise HTTPException(422,'Select active available items with Inventory variant mappings.')
    register=db.get(Register,policy.register_id) if policy.register_id else None
    if policy.register_id and (not register or not register.is_active):
        raise HTTPException(422,'Select an active register.')
    if policy.tender_accounts.get('cash') and (not register or
            register.accounting_financial_account_id!=policy.tender_accounts['cash']):
        raise HTTPException(422,'Cash must use the selected register’s verified drawer mapping.')
    # Approval is for a recurring exact shift label, not a particular session.
    # Actual current session and drawer custody are checked on every sale.
    after=policy.model_dump(mode='json')
    if before==after:
        return {'policy':after,'revision':revision(row),'runtime_enabled':runtime_enabled()}
    if row is None:
        row=SystemSetting(key=KEY)
    row.value_json=policy.model_dump_json()
    row.updated_by=user.username
    db.add(row)
    try:
        db.flush()
        write_audit_log(db,action='security.after_hours_policy_updated',entity_type='system_setting',
            entity_id=row.id,actor_user_id=user.id,actor_username=user.username,
            details={'before':before,'after':after},commit=False)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409,'Another settings change finished first. Reload before saving.') from None
    return {'policy':after,'revision':revision(row),'runtime_enabled':runtime_enabled()}


SOURCE = 'after_hours'


def sale_scope(db,user,*,lock=False):
    if not runtime_enabled() or user.role!='staff' or not user.is_active or user.must_change_password:
        raise HTTPException(403,'After-hours access is not active.')
    if not staff_choices(db).filter(User.id==user.id).first():
        raise HTTPException(403,'After-hours access requires an active named employee.')
    try:
        policy=parse_policy(policy_row(db,lock=lock))
    except HTTPException as exc:
        # No reviewed assignment can be inferred from unreadable owner settings.
        raise HTTPException(403,'After-hours access is not active.') from exc
    if not policy.enabled or user.id not in policy.user_ids:
        raise HTTPException(403,'After-hours access is not active.')
    # Check ALL open sessions for this register, including stale ones. A stale,
    # missing, ambiguous or differently named session never becomes a new sale.
    query=db.query(RegisterSession).filter_by(register_id=policy.register_id,status='open').order_by(RegisterSession.id)
    if lock:
        query=query.with_for_update().populate_existing()
    sessions=query.limit(2).all()
    if len(sessions)!=1:
        raise HTTPException(409,'No unique open after-hours shift. Ask the authorized cashier or manager to check drawer custody and open the correct shift.')
    session=sessions[0]
    if (session.business_date!=today_iso() or session.shift_name!=policy.shift_name
            or not session.opened_by_user_id or not session.register or not session.register.is_active):
        raise HTTPException(409,'Current named shift is unavailable. Ask the authorized cashier or manager to close and reconcile the previous shift and open today’s approved shift.')
    try:
        policy.authorize(user_id=user.id,active=user.is_active,must_change_password=user.must_change_password,
                         register_id=session.register_id,shift_name=session.shift_name,session_open=session.status=='open',now=datetime.now(UTC))
    except PermissionError as exc:
        raise HTTPException(403,str(exc)) from exc
    if policy.tender_accounts.get('cash') and policy.tender_accounts['cash']!=session.register.accounting_financial_account_id:
        raise HTTPException(409,'The assigned drawer mapping changed. Ask the owner to review it.')
    return policy,session


def order_projection(snapshot,db):
    keys=('id','order_no','register_id','register_name','register_session_id','cashier_name','business_date',
          'status','order_type','created_at','subtotal_amount','discount_amount','tax_amount',
          'service_charge_amount','total_amount','paid_amount','settled_amount','settlement_state','balance_due')
    result={key:snapshot.get(key) for key in keys}
    result['lines']=[{key:line.get(key) for key in ('id','catalog_item_id','item_name_snapshot','quantity','unit_price','line_total')}
                     for line in snapshot.get('lines',[])]
    result['payment_breakdown']=[{key:payment.get(key) for key in ('tender_type','amount_applied','amount_received','change_given','reference_no','settlement_state')}
                                 for payment in snapshot.get('payment_breakdown',[])]
    session=db.get(RegisterSession,snapshot.get('register_session_id'))
    result['after_hours_shift']=session.shift_name if session else None
    if snapshot.get('status')=='paid':
        result['receipt_profile']=public_receipt_profile(setting_json(db,'receipt_profile',default={}))
    return result


def scoped_order(db,order_id,user,session,*,lock=False):
    query=db.query(PosOrder).filter_by(id=order_id,source_channel=SOURCE,cashier_user_id=user.id,
                                      register_session_id=session.id,register_id=session.register_id)
    if lock:
        query=query.with_for_update().populate_existing()
    order=query.first()
    if not order:
        raise HTTPException(404,'Order not found in your assigned after-hours shift.')
    return order


@router.get('/menu')
def sales_menu(db:Session=Depends(get_db),user=Depends(get_current_user)):
    policy,session=sale_scope(db,user)
    return {'shift':session.shift_name,'register':session.register.name,'session_id':session.id,'business_date':session.business_date,
            'items':[{'id':i.id,'name':i.display_name,'category':i.category_name,'price':str(i.price)}
                     for i in item_choices(db).filter(CatalogItem.id.in_(policy.item_ids)).all()],
            'tenders':list(policy.tender_accounts)}


@router.post('/orders')
def create_sale(payload:SaleRequest,db:Session=Depends(get_db),user=Depends(get_current_user)):
    policy,session=sale_scope(db,user,lock=True)
    if payload.expected_session_id!=session.id:
        raise HTTPException(409,'The shift changed. Do not submit the saved sale again; ask the authorized cashier or manager to reconcile it.')
    try:
        policy.validate_items(payload)
    except PermissionError as exc:
        raise HTTPException(403,str(exc)) from exc
    canonical=OrderCreate(register_session_id=session.id,client_request_id=str(payload.client_request_id),
                          order_type='takeout',source_channel=SOURCE,service_area='After Hours',
                          lines=[OrderLineCreate(catalog_item_id=line.catalog_item_id,quantity=line.quantity) for line in payload.lines])
    try:
        replay=find_order_creation_replay(db,canonical,user.id)
    except OrderCreateReplayConflict as exc:
        raise HTTPException(409,str(exc)) from exc
    if replay is not None:
        return order_projection(replay,db)
    ids={line.catalog_item_id for line in payload.lines}
    if ids!={item.id for item in item_choices(db).filter(CatalogItem.id.in_(ids)).with_for_update().all()}:
        raise HTTPException(409,'An approved menu item is unavailable.')
    # Use the ordinary create orchestration (including its actor-bound replay
    # key and canonical pricing), but do not expose generic order permissions.
    return order_projection(add_order(canonical,db,user),db)


@router.get('/orders/{order_id}')
def read_sale(order_id:int,db:Session=Depends(get_db),user=Depends(get_current_user)):
    _policy,session=sale_scope(db,user)
    scoped_order(db,order_id,user,session)
    return order_projection(get_order(db,order_id),db)


@router.post('/orders/{order_id}/pay')
def pay_sale(order_id:int,payload:SalePayment,db:Session=Depends(get_db),user=Depends(get_current_user)):
    policy,session=sale_scope(db,user,lock=True)
    order=scoped_order(db,order_id,user,session,lock=True)
    try:
        account_id=policy.receiving_account(payload.tender)
    except PermissionError as exc:
        raise HTTPException(403,str(exc)) from exc
    reference=(payload.reference or '').strip() or None
    if order.status=='paid':
        # An identical retry returns the already committed receipt without any
        # new tender, cash movement, accounting or Inventory outbox record.
        payments=order.payments
        if (len(payments)!=1 or payments[0].tender_type!=payload.tender
                or Decimal(str(payments[0].amount_received))!=payload.amount_received
                or (payments[0].reference_no or None)!=reference
                or payments[0].accounting_financial_account_id!=account_id):
            raise HTTPException(409,'This sale already has a different recorded payment.')
        return order_projection(get_order(db,order_id),db)
    if (order.order_type!='takeout' or order.discount_amount!=0 or not order.lines or
            any(line.catalog_item_id not in policy.item_ids or line.discount_amount!=0 or line.note
                or line.quantity<1 or line.quantity!=line.quantity.to_integral_value() for line in order.lines)):
        raise HTTPException(409,'Order no longer matches the restricted sale policy. Ask the owner to review it.')
    if order.status!='draft':
        raise HTTPException(409,'This after-hours sale cannot be paid.')
    canonical=OrderPayPayload(payments=[OrderPaymentCreate(tender_type=payload.tender,
        amount_applied=order.total_amount,amount_received=payload.amount_received,
        reference_no=reference,accounting_financial_account_id=account_id)])
    # Ordinary settlement owns the transaction, cash movements, audit, receipt
    # state and all outbox messages. No parallel sale system is introduced.
    return order_projection(settle_order(order_id,canonical,db,user),db)
