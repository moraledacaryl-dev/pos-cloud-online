import hashlib
import re
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_permissions
from app.core.rate_limit import enforce_rate_limit
from app.core.settings import settings
from app.db.database import get_db
from app.models.entities import Role, User, UserRole
from app.models.staff_identity import PosUserStaffLink, StaffIdentity
from app.schemas.common import LoginPayload, PasswordChange, RefreshTokenPayload, UserCreate, UserUpdate
from app.services.audit_service import write_audit_log
from app.services.auth_service import (
    authenticate_user,
    create_access_token,
    create_refresh_token,
    ensure_admin_user,
    hash_password,
    revoke_all_sessions,
    revoke_refresh_token,
    rotate_refresh_token,
    verify_password,
)
from app.services.browser_auth import browser_refresh_token, clear_browser_auth_cookies, set_browser_auth_cookies
from app.services.kds_station_scope import station_scope
from app.services.permission_service import (
    assign_user_roles,
    ensure_permissions_seed,
    get_user_effective_permissions,
    get_user_permission_keys,
    get_user_roles,
    list_permissions,
    list_roles,
    operational_role_access,
)
from app.services.security_admin_policy import (
    is_privileged_role_name,
    role_codes_include_owner,
    safe_user_security_audit_details,
    validate_user_admin_change,
)
from app.services.staff_identity_service import set_user_staff_link

router = APIRouter()


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else 'unknown'


def _normalized_username(value: str | None) -> str:
    return str(value or '').strip().casefold()[:120] or 'empty'


def _token_fingerprint(value: str | None) -> str:
    return hashlib.sha256(str(value or '').encode('utf-8')).hexdigest()[:24]


def _enforce_login_limits(request: Request, username: str | None) -> None:
    ip = _client_ip(request)
    normalized = _normalized_username(username)
    enforce_rate_limit(f'auth:login:ip:{ip}', limit=20, window_seconds=60)
    enforce_rate_limit(f'auth:login:user:{normalized}', limit=8, window_seconds=60)
    enforce_rate_limit(f'auth:login:pair:{ip}:{normalized}', limit=6, window_seconds=60)


def _enforce_refresh_limits(request: Request, token: str | None) -> None:
    ip = _client_ip(request)
    fingerprint = _token_fingerprint(token)
    enforce_rate_limit(f'auth:refresh:ip:{ip}', limit=60, window_seconds=60)
    enforce_rate_limit(f'auth:refresh:token:{fingerprint}', limit=30, window_seconds=60)


def _user_payload(db: Session, user: User):
    perms = get_user_effective_permissions(db, user.id)
    return {
        'id': user.id,
        'username': user.username,
        'full_name': user.full_name,
        'role': user.role,
        'is_active': user.is_active,
        'must_change_password': bool(user.must_change_password),
        'session_version': int(user.session_version or 1),
        'force_logout_after_text': user.force_logout_after_text,
        'roles': [] if user.must_change_password else perms.get('roles', {}).get('roles', []),
        'permissions': [] if user.must_change_password else perms.get('permissions', []),
    }


def _role_codes_for_ids(db: Session, role_ids) -> list[str]:
    ids = [int(value) for value in (role_ids or [])]
    if not ids:
        return []
    return [str(row.code or '').strip().lower() for row in db.query(Role).filter(Role.id.in_(ids)).all()]


def _is_superuser(db: Session, user: User) -> bool:
    return is_privileged_role_name(user.role) or '*' in get_user_permission_keys(db, user)


def _target_is_superuser(db: Session, user: User) -> bool:
    roles = get_user_roles(db, user.id)
    return is_privileged_role_name(user.role) or role_codes_include_owner([row.get('code') for row in roles.get('roles', [])])


def _security_audit(db: Session, *, action: str, actor: User, target: User, details: dict, commit: bool = True):
    write_audit_log(
        db,
        action=action,
        entity_type='user',
        entity_id=target.id,
        actor_user_id=actor.id,
        actor_username=actor.username,
        details={'target_username': target.username, **details},
        commit=commit,
    )


def _validate_or_403(**kwargs):
    try:
        validate_user_admin_change(**kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


def _browser_session_enabled() -> bool:
    return settings.environment_name != 'test'


@router.post('/bootstrap')
def bootstrap(db: Session = Depends(get_db)):
    if not settings.bootstrap_enabled:
        raise HTTPException(status_code=403, detail='Default admin bootstrap is disabled in this environment')
    admin = ensure_admin_user(db)
    return {'ok': True, 'username': admin.username}


@router.post('/login')
def login(payload: LoginPayload, request: Request, response: Response, db: Session = Depends(get_db)):
    _enforce_login_limits(request, payload.username)
    user = authenticate_user(db, payload.username, payload.password)
    if not user:
        raise HTTPException(status_code=401, detail='Incorrect username or password')
    access_token = create_access_token(user.username, session_version=int(user.session_version or 1))
    refresh_token = create_refresh_token(db, user, user_agent=request.headers.get('user-agent'), ip_address=_client_ip(request))
    user_payload = _user_payload(db, user)
    if _browser_session_enabled():
        set_browser_auth_cookies(response, access_token, refresh_token)
        return {'ok': True, 'user': user_payload}
    return {'access_token': access_token, 'refresh_token': refresh_token, 'token_type': 'bearer', 'user': user_payload}


@router.post('/refresh')
def refresh(request: Request, response: Response, payload: RefreshTokenPayload | None = None, db: Session = Depends(get_db)):
    token = browser_refresh_token(request)
    if not token and payload is not None:
        token = payload.refresh_token
    _enforce_refresh_limits(request, token)
    if not token:
        raise HTTPException(status_code=401, detail='Refresh token is invalid or expired')
    rotated = rotate_refresh_token(db, token, user_agent=request.headers.get('user-agent'), ip_address=_client_ip(request))
    if not rotated:
        clear_browser_auth_cookies(response)
        raise HTTPException(status_code=401, detail='Refresh token is invalid or expired')
    user = rotated['user']
    access_token = create_access_token(user.username, session_version=int(user.session_version or 1))
    user_payload = _user_payload(db, user)
    if _browser_session_enabled():
        set_browser_auth_cookies(response, access_token, rotated['refresh_token'])
        return {'ok': True, 'user': user_payload}
    return {'access_token': access_token, 'refresh_token': rotated['refresh_token'], 'token_type': 'bearer', 'user': user_payload}


@router.post('/logout')
def logout(request: Request, response: Response, payload: RefreshTokenPayload | None = None, db: Session = Depends(get_db)):
    token = browser_refresh_token(request)
    if not token and payload is not None:
        token = payload.refresh_token
    result = revoke_refresh_token(db, token) if token else {'ok': True}
    clear_browser_auth_cookies(response)
    return result


@router.post('/logout-all')
def logout_all(response: Response, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    result = revoke_all_sessions(db, current_user, reason='user_logout_all')
    clear_browser_auth_cookies(response)
    _security_audit(db, action='security.sessions_revoked_self', actor=current_user, target=current_user, details={})
    return result


@router.post('/users/{user_id}/force-logout')
def force_logout_user(user_id: int, db: Session = Depends(get_db), user: User = Depends(require_permissions('users.manage'))):
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=404, detail='User not found')
    _validate_or_403(
        actor_user_id=user.id,
        target_user_id=target.id,
        actor_is_superuser=_is_superuser(db, user),
        target_is_superuser=_target_is_superuser(db, target),
        sensitive_fields_present=True,
    )
    result = revoke_all_sessions(db, target, reason=f'forced_by:{user.username}')
    _security_audit(db, action='security.user_force_logout', actor=user, target=target, details={})
    return result


@router.get('/me')
def me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    payload = _user_payload(db, user)
    if user.role == 'kitchen_barista':
        # Combined permissions cannot identify which role supplied kitchen.view.
        # These are navigation hints only. The KDS still checks its own permission.
        payload['ticket_stations'] = [
            station for role, station in (('kitchen', 'kitchen'), ('barista', 'cafe'))
            if user.is_active and 'kitchen.view' in payload['permissions']
            and operational_role_access(db, role)['tickets']
        ]
    scope = station_scope(db, user)
    if scope is not None:
        if not ({'kitchen.view', '*'} & set(payload['permissions'])):
            scope = ()
        payload['kds_station_scope'] = list(scope)
        if 'ticket_stations' in payload:
            payload['ticket_stations'] = [station for station in payload['ticket_stations'] if station in scope]
    return payload


@router.post('/change-password')
def change_password(payload: PasswordChange, request: Request, response: Response,
                    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    enforce_rate_limit(f'auth:change-password:{current_user.id}', limit=6, window_seconds=60)
    generation = int(current_user.session_version or 1)
    target = db.query(User).filter(User.id == current_user.id).populate_existing().with_for_update().first()
    if not target or not target.is_active or int(target.session_version or 1) != generation:
        raise HTTPException(status_code=401, detail='Your session changed. Sign in again.')
    if not verify_password(payload.current_password, target.hashed_password):
        raise HTTPException(status_code=400, detail='Current password is incorrect.')
    new_password = payload.new_password
    classes = sum((any(c.islower() for c in new_password), any(c.isupper() for c in new_password),
                   any(c.isdigit() for c in new_password), any(not c.isalnum() and not c.isspace() for c in new_password)))
    if classes < 3:
        raise HTTPException(status_code=422, detail='Use at least three of: lowercase, uppercase, digits and symbols.')
    if new_password.casefold() == target.username.casefold() or verify_password(new_password, target.hashed_password):
        raise HTTPException(status_code=422, detail='Choose a different password, not your temporary password or username.')
    target.hashed_password = hash_password(new_password)
    target.must_change_password = False
    revoke_all_sessions(db, target, reason='password_changed', credential_change=True, commit=False)
    _security_audit(db, action='security.password_changed_self', actor=target, target=target, details={}, commit=False)
    access_token = create_access_token(target.username, session_version=int(target.session_version or 1))
    refresh_token = create_refresh_token(db, target, user_agent=request.headers.get('user-agent'), ip_address=_client_ip(request), commit=False)
    db.commit()
    user_payload = _user_payload(db, target)
    if _browser_session_enabled():
        set_browser_auth_cookies(response, access_token, refresh_token)
        return {'ok': True, 'user': user_payload}
    return {'access_token': access_token, 'refresh_token': refresh_token, 'token_type': 'bearer', 'user': user_payload}


@router.get('/users')
def list_users(db: Session = Depends(get_db), user: User = Depends(require_permissions('users.manage'))):
    rows = db.query(User).order_by(User.username.asc()).all()
    out = []
    for row in rows:
        roles = get_user_roles(db, row.id)
        out.append({
            'id': row.id,
            'username': row.username,
            'full_name': row.full_name,
            'role': row.role,
            'is_active': bool(row.is_active),
            'must_change_password': bool(row.must_change_password),
            'session_version': int(row.session_version or 1),
            'force_logout_after_text': row.force_logout_after_text,
            'role_ids': roles.get('role_ids', []),
            'roles': roles.get('roles', []),
        })
    return out


class LinkedStaffEnroll(BaseModel):
    model_config = ConfigDict(extra='forbid')
    staff_identity_id: int = Field(gt=0)
    role: Literal['staff', 'kitchen', 'barista', 'kitchen_barista']
    breakfast_drinks: bool = False
    credential_delivery: Literal['owner_reset', 'show_once'] = 'owner_reset'


@router.post('/users/enroll-staff')
def enroll_staff_user(payload: LinkedStaffEnroll, response: Response, db: Session = Depends(get_db),
                      user: User = Depends(require_permissions('users.manage'))):
    """Atomically enroll a current Staff identity with the owner's selected operational role."""
    if str(user.role or '').strip().lower() != 'owner':
        raise HTTPException(status_code=403, detail='Only the owner can enroll linked staff.')
    if payload.breakfast_drinks and payload.role != 'kitchen':
        raise HTTPException(status_code=422, detail='Breakfast drink access is only an extra kitchen duty.')
    response.headers['Cache-Control'] = 'no-store, private'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    response.headers['Vary'] = 'Cookie, Authorization'
    try:
        identity = db.query(StaffIdentity).filter_by(id=payload.staff_identity_id).with_for_update().first()
        if not identity or not identity.is_active:
            raise ValueError('Staff identity unavailable')
        username = identity.employee_code.strip().lower()
        if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,63}', username):
            raise ValueError('Invalid staff code')
        if not identity.display_name or not identity.display_name.strip():
            raise ValueError('Invalid staff name')
        if db.query(PosUserStaffLink).filter_by(staff_identity_id=identity.id).first():
            raise ValueError('Identity already linked')
        if db.query(User).filter(
            (func.lower(User.username) == username)
            | (func.lower(func.trim(User.full_name)) == identity.display_name.strip().lower())
        ).first():
            raise ValueError('Existing user collision')
        ensure_permissions_seed(db, commit=False)
        if payload.role == 'kitchen':
            access = operational_role_access(db, 'kitchen')
            if not access['tickets'] or access['terminal']:
                raise ValueError('Kitchen role must have tickets enabled and checkout disabled')
        if payload.role in {'barista', 'kitchen_barista'} and not operational_role_access(db, 'barista')['tickets']:
            raise ValueError('Barista tickets must be enabled')
        if payload.role == 'kitchen_barista' and not operational_role_access(db, 'kitchen')['tickets']:
            raise ValueError('Kitchen tickets must be enabled')
        if payload.breakfast_drinks and not operational_role_access(db, 'barista')['tickets']:
            raise ValueError('Barista tickets must be enabled')
        role_codes = [payload.role] + (['barista'] if payload.breakfast_drinks else [])
        role_rows = db.query(Role).filter(Role.code.in_(role_codes), Role.is_active.is_(True)).all()
        if {r.code for r in role_rows} != set(role_codes):
            raise ValueError('Role unavailable')
        ids = sorted(r.id for r in role_rows)
        temporary = 'Aa7!' + secrets.token_urlsafe(24)
        obj = User(username=username, full_name=identity.display_name, hashed_password=hash_password(temporary),
                   role=payload.role, is_active=True, session_version=1, must_change_password=True)
        db.add(obj)
        db.flush()
        db.add_all(UserRole(user_id=obj.id, role_id=rid) for rid in ids)
        linked = set_user_staff_link(db, obj.id, identity.id, commit=False)
        if linked['staff_identity_id'] != identity.id:
            raise ValueError('Staff identity not linked')
        _security_audit(db, action='security.user_created', actor=user, target=obj,
                        details=safe_user_security_audit_details(
                            changed_fields={'username', 'full_name', 'role', 'role_ids', 'password', 'is_active'},
                            role_ids=ids, is_active=True), commit=False)
        result = {'id': obj.id, 'username': obj.username, 'role': obj.role,
                  'staff_identity_id': identity.id, 'linked': True, 'must_change_password': True,
                  'credential_delivery': payload.credential_delivery,
                  'requires_owner_reset': payload.credential_delivery == 'owner_reset'}
        if payload.credential_delivery == 'show_once':
            result['temporary_password'] = temporary
        db.commit()
        return result
    except (IntegrityError, LookupError, ValueError):
        db.rollback()
        raise HTTPException(status_code=409, detail='Linked account not created. Check identity, existing users, and role access.') from None


@router.post('/users')
def create_user(payload: UserCreate, db: Session = Depends(get_db), user: User = Depends(require_permissions('users.manage'))):
    if db.query(User).filter(User.username == payload.username).first():
        raise HTTPException(status_code=400, detail='Username already exists')
    role_codes = _role_codes_for_ids(db, payload.role_ids)
    if ('kitchen_barista' in role_codes or payload.role == 'kitchen_barista') and user.role != 'owner':
        raise HTTPException(status_code=403, detail='Only the owner can grant combined work roles.')
    _validate_or_403(
        actor_user_id=user.id,
        target_user_id=None,
        actor_is_superuser=_is_superuser(db, user),
        requested_legacy_role=payload.role,
        requested_role_codes=role_codes,
        authorization_fields_present=True,
        sensitive_fields_present=True,
    )
    obj = User(username=payload.username, full_name=payload.full_name, hashed_password=hash_password(payload.password), role=payload.role, is_active=payload.is_active, session_version=1, must_change_password=True)
    db.add(obj)
    db.commit()
    db.refresh(obj)
    if payload.role_ids:
        assign_user_roles(db, obj.id, payload.role_ids)
    _security_audit(
        db,
        action='security.user_created',
        actor=user,
        target=obj,
        details=safe_user_security_audit_details(changed_fields={'username', 'full_name', 'role', 'role_ids', 'password', 'is_active'}, role_ids=payload.role_ids, is_active=payload.is_active),
    )
    roles = get_user_roles(db, obj.id)
    return {
        'id': obj.id,
        'username': obj.username,
        'full_name': obj.full_name,
        'role': obj.role,
        'is_active': bool(obj.is_active),
        'must_change_password': bool(obj.must_change_password),
        'session_version': int(obj.session_version or 1),
        'force_logout_after_text': obj.force_logout_after_text,
        'role_ids': roles.get('role_ids', []),
        'roles': roles.get('roles', []),
    }


@router.put('/users/{user_id}')
def update_user(user_id: int, payload: UserUpdate, db: Session = Depends(get_db), user: User = Depends(require_permissions('users.manage'))):
    obj = db.query(User).filter(User.id == user_id).with_for_update().first()
    if not obj:
        raise HTTPException(status_code=404, detail='User not found')
    data = payload.model_dump(exclude_unset=True)
    changed_fields = set(data.keys())
    role_codes = _role_codes_for_ids(db, payload.role_ids) if payload.role_ids is not None else []
    if ('kitchen_barista' in role_codes or data.get('role') == 'kitchen_barista' or obj.role == 'kitchen_barista') and user.role != 'owner':
        raise HTTPException(status_code=403, detail='Only the owner can change combined work roles.')
    _validate_or_403(
        actor_user_id=user.id,
        target_user_id=obj.id,
        actor_is_superuser=_is_superuser(db, user),
        target_is_superuser=_target_is_superuser(db, obj),
        requested_legacy_role=data.get('role') if 'role' in data else None,
        requested_role_codes=role_codes if payload.role_ids is not None else None,
        requested_is_active=data.get('is_active') if 'is_active' in data else None,
        authorization_fields_present=bool({'role', 'role_ids'} & changed_fields),
        sensitive_fields_present=bool({'password', 'is_active', 'role', 'role_ids'} & changed_fields),
    )
    should_revoke_sessions = False
    credential_change = bool(data.get('password'))
    if credential_change:
        obj.hashed_password = hash_password(data.pop('password'))
        obj.must_change_password = True
        should_revoke_sessions = True
    if 'is_active' in data and not data.get('is_active'):
        should_revoke_sessions = True
    for key, value in data.items():
        if key in {'role_ids', 'password'}:
            continue
        setattr(obj, key, value)
    db.add(obj)
    if should_revoke_sessions:
        revoke_all_sessions(db, obj, reason='user_update_security_change', credential_change=credential_change, commit=False)
    db.commit()
    db.refresh(obj)
    if payload.role_ids is not None:
        assign_user_roles(db, obj.id, payload.role_ids)
    _security_audit(
        db,
        action='security.user_updated',
        actor=user,
        target=obj,
        details=safe_user_security_audit_details(changed_fields=changed_fields, role_ids=payload.role_ids if payload.role_ids is not None else None, is_active=payload.is_active if 'is_active' in changed_fields else None),
    )
    roles = get_user_roles(db, obj.id)
    return {
        'id': obj.id,
        'username': obj.username,
        'full_name': obj.full_name,
        'role': obj.role,
        'is_active': bool(obj.is_active),
        'must_change_password': bool(obj.must_change_password),
        'session_version': int(obj.session_version or 1),
        'force_logout_after_text': obj.force_logout_after_text,
        'role_ids': roles.get('role_ids', []),
        'roles': roles.get('roles', []),
    }


class StaffWorkRoleUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    role: Literal['staff', 'kitchen', 'barista', 'kitchen_barista', 'cafe']


@router.put('/users/{user_id}/work-role')
def update_staff_work_role(user_id: int, payload: StaffWorkRoleUpdate, db: Session = Depends(get_db),
                           user: User = Depends(require_permissions('users.manage'))):
    if user.role != 'owner':
        raise HTTPException(status_code=403, detail='Only the owner can assign staff work roles.')
    obj = db.query(User).filter_by(id=user_id).with_for_update().first()
    if not obj or obj.id == user.id or not obj.is_active or obj.role not in {'staff','kitchen','barista','kitchen_barista','cafe'} or _target_is_superuser(db, obj):
        raise HTTPException(status_code=409, detail='Choose an active linked staff account.')
    identity = db.query(StaffIdentity).join(PosUserStaffLink, PosUserStaffLink.staff_identity_id == StaffIdentity.id).filter(
        PosUserStaffLink.user_id == obj.id, StaffIdentity.is_active.is_(True)).first()
    if not identity:
        raise HTTPException(status_code=409, detail='Choose an active linked staff account.')
    # Role settings are authoritative; the combined role never grants owner/admin.
    ensure_permissions_seed(db, commit=False)
    role = db.query(Role).filter_by(code=payload.role, is_active=True).first()
    if not role:
        raise HTTPException(status_code=409, detail='Work role unavailable.')
    if obj.role == payload.role:
        return {'id': obj.id, 'role': obj.role, 'updated': False}
    obj.role = payload.role
    assign_user_roles(db, obj.id, [role.id], commit=False)
    revoke_all_sessions(db, obj, reason='staff_work_role_changed', commit=False)
    _security_audit(db, action='security.user_updated', actor=user, target=obj,
                    details=safe_user_security_audit_details(changed_fields={'role','role_ids'}, role_ids=[role.id]), commit=False)
    db.commit()
    return {'id': obj.id, 'role': obj.role, 'updated': True}


@router.get('/roles')
def get_roles(db: Session = Depends(get_db), user: User = Depends(require_permissions('users.manage'))):
    return list_roles(db)


@router.get('/permissions')
def get_permissions(db: Session = Depends(get_db), user: User = Depends(require_permissions('users.manage'))):
    return list_permissions(db)
