from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import require_any_permissions
from app.core.rate_limit import enforce_rate_limit
from app.db.database import get_db
from app.services.approval_guard import discount_order_authorization_payload
from app.services.approval_service import (
    approve_manager_approval,
    authorize_approval_with_credentials,
    list_manager_approvals,
    reject_manager_approval,
)

router = APIRouter()


class ApprovalDecisionRequest(BaseModel):
    decision_note: str | None = None


class ApprovalAuthorizeRequest(BaseModel):
    manager_username: str = Field(min_length=1, max_length=100)
    manager_password: str = Field(min_length=1, max_length=255)
    approval_type: str
    entity_type: str
    entity_id: str | int | None = None
    requested_reason: str | None = None
    protected_payload: dict | list | None = None


def _approval_auth_limits(http_request: Request, manager_username: str) -> None:
    ip = http_request.client.host if http_request.client else 'unknown'
    username = str(manager_username or '').strip().casefold()[:100] or 'empty'
    enforce_rate_limit(f'auth:manager-approval:ip:{ip}', limit=20, window_seconds=60)
    enforce_rate_limit(f'auth:manager-approval:user:{username}', limit=8, window_seconds=60)
    enforce_rate_limit(f'auth:manager-approval:pair:{ip}:{username}', limit=6, window_seconds=60)


@router.post('/authorize')
def authorize_approval(request: ApprovalAuthorizeRequest, http_request: Request, db: Session = Depends(get_db), user=Depends(require_any_permissions('pos.use', 'orders.manage', 'cash.manage', 'sessions.manage', 'room_charges.manage'))):
    _approval_auth_limits(http_request, request.manager_username)
    try:
        protected = request.protected_payload
        if request.approval_type.strip().lower() == 'discount' and request.entity_type.strip() == 'order':
            protected = discount_order_authorization_payload(db, protected, request.entity_id)
        return authorize_approval_with_credentials(
            db,
            requester=user,
            manager_username=request.manager_username,
            manager_password=request.manager_password,
            approval_type=request.approval_type,
            entity_type=request.entity_type,
            entity_id=request.entity_id,
            requested_reason=request.requested_reason,
            protected_payload=protected,
        )
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=403, detail=str(e))


@router.get('')
def approvals(status: str | None = None, approval_type: str | None = None, entity_type: str | None = None, requested_by_user_id: int | None = None, approved_by_user_id: int | None = None, date_from: str | None = None, date_to: str | None = None, q: str | None = None, limit: int = Query(default=200, ge=1, le=500), db: Session = Depends(get_db), user=Depends(require_any_permissions('settings.manage', 'users.manage', 'reports.view', 'approvals.view'))):
    return list_manager_approvals(db, status=status, approval_type=approval_type, entity_type=entity_type, requested_by_user_id=requested_by_user_id, approved_by_user_id=approved_by_user_id, date_from=date_from, date_to=date_to, q=q, limit=limit)


@router.get('/{approval_id}')
def get_approval(approval_id: int, db: Session = Depends(get_db), user=Depends(require_any_permissions('settings.manage', 'users.manage', 'reports.view', 'approvals.view'))):
    approvals = list_manager_approvals(db, limit=1, approval_id=approval_id)
    if not approvals:
        raise HTTPException(status_code=404, detail='Approval not found')
    return approvals[0]


@router.post('/{approval_id}/approve')
def approve_approval(approval_id: int, request: ApprovalDecisionRequest, db: Session = Depends(get_db), user=Depends(require_any_permissions('settings.manage', 'users.manage', 'approvals.manage'))):
    try:
        return approve_manager_approval(db, approval_id, user.id, request.decision_note)
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))


@router.post('/{approval_id}/reject')
def reject_approval(approval_id: int, request: ApprovalDecisionRequest, db: Session = Depends(get_db), user=Depends(require_any_permissions('settings.manage', 'users.manage', 'approvals.manage'))):
    try:
        return reject_manager_approval(db, approval_id, user.id, request.decision_note)
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
