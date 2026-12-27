"""Owner-only configuration for a separately gated after-hours POS lane."""
from __future__ import annotations

import hashlib
import os

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.database import get_db
from app.models.entities import CatalogItem, Register, RegisterSession, SystemSetting, User
from app.models.staff_identity import PosUserStaffLink, StaffIdentity
from app.services.after_hours_policy import AfterHoursPolicy
from app.services.audit_service import write_audit_log
from app.services.pos_service import today_iso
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
    if policy.shift_session_id:
        session=db.get(RegisterSession,policy.shift_session_id)
        if (not session or session.register_id!=policy.register_id or session.status!='open'
                or session.business_date!=today_iso() or not (session.shift_name or '').strip()):
            raise HTTPException(422,'Select the current named open shift for that register.')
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
