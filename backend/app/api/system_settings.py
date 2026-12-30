import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_any_permissions, require_permissions
from app.db.database import get_db
from app.models.entities import SystemSetting
from app.schemas.common import SystemSettingsUpdate
from app.services.audit_service import write_audit_log
from app.services.permission_service import OPERATIONAL_ROLE_DEFAULTS, operational_role_access
from app.services.pos_service import save_setting_json, setting_json
from app.services.security_admin_policy import is_privileged_role_name

router = APIRouter()
SENSITIVE_SYNC_FIELDS = {'api_token', 'integration_secret'}
RECEIPT_PROFILE_FIELDS = {
    'registration_status',
    'tax_registration_type',
    'registered_name',
    'trade_name',
    'business_address',
    'tin',
    'branch_code',
    'machine_identification_number',
    'serial_number',
    'permit_to_use_number',
    'permit_date',
    'accreditation_number',
    'accreditation_date',
    'footer_message',
}
RECEIPT_PROFILE_REQUIRED = {
    'tax_registration_type',
    'registered_name',
    'business_address',
    'tin',
    'branch_code',
    'machine_identification_number',
    'serial_number',
    'permit_to_use_number',
}


def public_receipt_profile(value: dict | None) -> dict:
    source = value if isinstance(value, dict) else {}
    return {key: str(source.get(key) or '').strip()[:500] for key in RECEIPT_PROFILE_FIELDS}


def public_accounting_sync(settings: dict | None) -> dict:
    public = dict(settings or {})
    for field in SENSITIVE_SYNC_FIELDS:
        value = public.pop(field, '')
        public[f'{field}_configured'] = bool(value)
    return public

DEFAULT_TABLE_LAYOUT = {
    'areas': ['Lobby', 'Terrace', 'Garden', 'Gazebo', 'Above Kitchen', 'Pool', 'Room Service', 'Takeout'],
    'tables': [
        {'id': 'l1', 'area': 'Lobby', 'code': 'L1', 'x': 16, 'y': 24, 'seats': 4, 'shape': 'round'},
        {'id': 'l2', 'area': 'Lobby', 'code': 'L2', 'x': 56, 'y': 26, 'seats': 4, 'shape': 'round'},
        {'id': 'lounge', 'area': 'Lobby', 'code': 'Lounge', 'x': 32, 'y': 62, 'seats': 6, 'shape': 'sofa'},
        {'id': 'tr1', 'area': 'Terrace', 'code': 'TR1', 'x': 12, 'y': 22, 'seats': 2, 'shape': 'umbrella'},
        {'id': 'tr2', 'area': 'Terrace', 'code': 'TR2', 'x': 46, 'y': 26, 'seats': 4, 'shape': 'umbrella'},
        {'id': 'tr3', 'area': 'Terrace', 'code': 'TR3', 'x': 72, 'y': 58, 'seats': 4, 'shape': 'square'},
        {'id': 'g1', 'area': 'Garden', 'code': 'G1', 'x': 16, 'y': 30, 'seats': 4, 'shape': 'umbrella'},
        {'id': 'g2', 'area': 'Garden', 'code': 'G2', 'x': 48, 'y': 18, 'seats': 4, 'shape': 'umbrella'},
        {'id': 'g3', 'area': 'Garden', 'code': 'G3', 'x': 68, 'y': 64, 'seats': 6, 'shape': 'round'},
        {'id': 'gz1', 'area': 'Gazebo', 'code': 'Gazebo 1', 'x': 30, 'y': 36, 'seats': 8, 'shape': 'gazebo'},
        {'id': 'gz2', 'area': 'Gazebo', 'code': 'Gazebo 2', 'x': 66, 'y': 58, 'seats': 6, 'shape': 'gazebo'},
        {'id': 'ak1', 'area': 'Above Kitchen', 'code': 'AK1', 'x': 18, 'y': 24, 'seats': 4, 'shape': 'square'},
        {'id': 'ak2', 'area': 'Above Kitchen', 'code': 'AK2', 'x': 58, 'y': 28, 'seats': 4, 'shape': 'square'},
        {'id': 'ak3', 'area': 'Above Kitchen', 'code': 'AK3', 'x': 42, 'y': 66, 'seats': 6, 'shape': 'rectangle'},
        {'id': 'p1', 'area': 'Pool', 'code': 'Pool 1', 'x': 18, 'y': 26, 'seats': 4, 'shape': 'umbrella'},
        {'id': 'p2', 'area': 'Pool', 'code': 'Pool 2', 'x': 52, 'y': 24, 'seats': 4, 'shape': 'umbrella'},
        {'id': 'cabana', 'area': 'Pool', 'code': 'Cabana', 'x': 68, 'y': 66, 'seats': 6, 'shape': 'cabana'},
    ],
}


class WorkspaceAccessInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tickets: StrictBool
    terminal: StrictBool
    recipes: StrictBool


@router.get('/role-access')
def get_role_access(db: Session = Depends(get_db), user=Depends(require_permissions('settings.manage'))):
    return {
        'roles': {code: operational_role_access(db, code) for code in OPERATIONAL_ROLE_DEFAULTS},
        'can_edit': is_privileged_role_name(user.role),
    }


@router.put('/role-access/{code}')
def update_role_access(code: str, payload: WorkspaceAccessInput, db: Session = Depends(get_db),
                       user=Depends(require_permissions('settings.manage'))):
    if not is_privileged_role_name(user.role):
        raise HTTPException(403, 'Only an owner or administrator can change workspace permissions.')
    if code not in OPERATIONAL_ROLE_DEFAULTS:
        raise HTTPException(404, 'That operational role does not exist.')
    selected = payload.model_dump()
    if not any(selected.values()):
        raise HTTPException(422, 'Select at least one workspace. To block sign-in, deactivate the user.')
    key = f'operational_role_access.{code}'
    row = db.query(SystemSetting).filter_by(key=key).with_for_update().first()
    before = operational_role_access(db, code)
    if before == selected:
        return {'role': code, 'access': selected}
    if row is None:
        row = SystemSetting(key=key)
    row.value_json = json.dumps(selected)
    row.updated_by = user.username
    db.add(row)
    try:
        db.flush()
        write_audit_log(db, action='security.role_workspace_access_updated', entity_type='system_setting',
                        entity_id=row.id, actor_user_id=user.id, actor_username=user.username,
                        details={'role': code, 'previous': before, 'access': selected}, commit=False)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, 'Another settings change finished first. Refresh and try again.') from None
    return {'role': code, 'access': selected}


@router.get('')
def get_settings(request: Request, response: Response, db: Session = Depends(get_db),
                 user=Depends(get_current_user), breakfast_check: bool = False):
    if breakfast_check:
        from app.api.breakfast_readiness import check_setup
        from app.api.my_work import same_operator

        # Exact owner check only. Generic permission discovery can seed role records.
        return check_setup(db, same_operator(request, response, user))
    require_permissions('settings.manage')(db, user)
    return {
        'accounting_sync': public_accounting_sync(setting_json(db, 'accounting_sync', default={})),
        'ui_preferences': setting_json(db, 'ui_preferences', default={}),
        'receipt_profile': public_receipt_profile(setting_json(db, 'receipt_profile', default={})),
    }


@router.put('')
def update_settings(payload: SystemSettingsUpdate, db: Session = Depends(get_db), current_user=Depends(require_permissions('settings.manage'))):
    data = payload.model_dump(exclude_unset=True)
    if 'accounting_sync' in data:
        accounting_sync = data['accounting_sync'] or {}
        stored_sync = setting_json(db, 'accounting_sync', default={}) or {}
        mode = str(accounting_sync.get('mode') or 'current_erp').strip().lower()
        if mode != 'current_erp':
            raise HTTPException(status_code=400, detail='Only current_erp accounting sync is supported. The integration facade is not available yet.')
        next_sync = {**stored_sync, **accounting_sync, 'mode': 'current_erp'}
        for field in SENSITIVE_SYNC_FIELDS:
            next_sync.pop(f'{field}_configured', None)
            if not accounting_sync.get(field):
                if stored_sync.get(field):
                    next_sync[field] = stored_sync[field]
                else:
                    next_sync.pop(field, None)
        save_setting_json(db, 'accounting_sync', next_sync, username=getattr(current_user, 'username', None))
    if 'ui_preferences' in data:
        save_setting_json(db, 'ui_preferences', data['ui_preferences'] or {}, username=getattr(current_user, 'username', None))
    if 'receipt_profile' in data:
        receipt_profile = public_receipt_profile(data['receipt_profile'])
        status = receipt_profile.get('registration_status') or 'unregistered'
        if status not in {'unregistered', 'registered'}:
            raise HTTPException(status_code=400, detail='Receipt registration status must be registered or unregistered.')
        receipt_profile['registration_status'] = status
        if status == 'registered':
            if receipt_profile.get('tax_registration_type') not in {'vat', 'non_vat'}:
                raise HTTPException(status_code=400, detail='Choose VAT Registered or Non-VAT for official invoices.')
            missing = sorted(field for field in RECEIPT_PROFILE_REQUIRED if not receipt_profile.get(field))
            if missing:
                raise HTTPException(status_code=400, detail=f'Complete the registered receipt profile: {", ".join(missing)}.')
        save_setting_json(db, 'receipt_profile', receipt_profile, username=getattr(current_user, 'username', None))
    return {
        'ok': True,
        'accounting_sync': public_accounting_sync(setting_json(db, 'accounting_sync', default={})),
        'ui_preferences': setting_json(db, 'ui_preferences', default={}),
        'receipt_profile': public_receipt_profile(setting_json(db, 'receipt_profile', default={})),
    }


@router.get('/receipt-profile')
def get_receipt_profile(db: Session = Depends(get_db), user=Depends(require_any_permissions('pos.use', 'orders.manage', 'reports.view', 'settings.manage'))):
    return public_receipt_profile(setting_json(db, 'receipt_profile', default={}))


@router.get('/table-layout')
def get_table_layout(db: Session = Depends(get_db), user=Depends(require_any_permissions('pos.use', 'orders.manage', 'settings.manage'))):
    prefs = setting_json(db, 'ui_preferences', default={}) or {}
    return prefs.get('table_layout') or DEFAULT_TABLE_LAYOUT


@router.put('/table-layout')
def update_table_layout(payload: dict, db: Session = Depends(get_db), current_user=Depends(require_permissions('settings.manage'))):
    prefs = setting_json(db, 'ui_preferences', default={}) or {}
    layout = {
        'areas': payload.get('areas') if isinstance(payload.get('areas'), list) else DEFAULT_TABLE_LAYOUT['areas'],
        'tables': payload.get('tables') if isinstance(payload.get('tables'), list) else [],
    }
    prefs['table_layout'] = layout
    save_setting_json(db, 'ui_preferences', prefs, username=getattr(current_user, 'username', None))
    return layout
