from __future__ import annotations

from contextlib import contextmanager

from sqlalchemy.orm import Session

from app.models.entities import PosOrder, User
from app.schemas.common import OrderCreate, OrderLineCreate, OrderUpdate
from app.services.approval_service import (
    approve_grant,
    consume_approval_grant,
    request_approval,
    reset_active_consumed_grant,
    set_active_consumed_grant,
    user_can_manage_approvals,
)


def protected_payload(payload) -> dict:
    if hasattr(payload, 'model_dump'):
        # An explicit null in an order update can clear a real field, while
        # omission keeps it. Preserve that distinction in discount grants.
        order_payload = isinstance(payload, (OrderCreate, OrderUpdate))
        data = payload.model_dump(exclude_none=not order_payload, exclude_unset=True)
    elif isinstance(payload, dict):
        data = dict(payload)
    else:
        data = {}
    data.pop('approved_by_user_id', None)
    data.pop('approval_grant_uuid', None)
    return data


def discount_order_authorization_payload(db: Session, raw, entity_id: str | int | None) -> dict:
    """Bind the same validated order action at authorization and consumption.

    The browser sends JSON numbers and explicit nulls, while the order route
    parses validated Decimal/optional fields. The grant must hash precisely
    that typed action, never an unvalidated wire representation.
    """
    if not isinstance(raw, dict):
        raise ValueError('Discount approval requires the exact order payload.')
    source = dict(raw)
    schema = OrderCreate if entity_id is None else OrderUpdate
    if entity_id is not None and 'register_session_id' in source:
        # Older cached POS clients include the create-only register field.
        # It cannot update an order: only the actual saved session is valid.
        session_id = source.pop('register_session_id')
        order = db.get(PosOrder, int(entity_id))
        if not order or type(session_id) is not int or session_id != order.register_session_id:
            raise ValueError('Discount approval register session does not match the saved order.')
    if {'approved_by_user_id', 'approval_grant_uuid'} & source.keys():
        raise ValueError('Discount approval payload cannot include an approver or another grant.')
    if source.keys() - schema.model_fields.keys():
        raise ValueError('Discount approval contains unrecognized order fields.')
    lines = source.get('lines')
    if isinstance(lines, list) and any(
        isinstance(line, dict) and line.keys() - OrderLineCreate.model_fields.keys()
        for line in lines
    ):
        raise ValueError('Discount approval contains unrecognized order line fields.')
    return protected_payload(schema.model_validate(source))


def reject_legacy_client_approver(payload) -> None:
    if getattr(payload, 'approved_by_user_id', None) is not None:
        raise ValueError('Client-supplied approved_by_user_id is not accepted. Use a server-verified manager approval grant.')


def _self_authorized_grant(
    db: Session,
    *,
    requester: User,
    approval_type: str,
    entity_type: str,
    entity_id: str | int | None,
    requested_reason: str | None,
    protected: dict,
) -> dict:
    if not user_can_manage_approvals(db, requester, commit=False):
        raise ValueError('Manager approval is required before this action can be completed.')
    grant = request_approval(
        db,
        approval_type=approval_type,
        entity_type=entity_type,
        entity_id=entity_id,
        requested_by_user_id=requester.id,
        requested_reason=requested_reason,
        protected_payload=protected,
        commit=False,
    )
    return approve_grant(db, grant['id'], requester, decision_note='Authenticated manager self-action', commit=False)


@contextmanager
def consume_protected_approval(
    db: Session,
    *,
    requester: User,
    payload,
    approval_type: str,
    entity_type: str,
    entity_id: str | int | None,
    requested_reason: str | None = None,
):
    reject_legacy_client_approver(payload)
    protected = protected_payload(payload)
    approval_uuid = getattr(payload, 'approval_grant_uuid', None)
    if approval_uuid:
        grant = consume_approval_grant(
            db,
            approval_uuid=approval_uuid,
            requester_user_id=requester.id,
            approval_type=approval_type,
            entity_type=entity_type,
            entity_id=entity_id,
            protected_payload=protected,
            commit=False,
        )
    else:
        approved = _self_authorized_grant(
            db,
            requester=requester,
            approval_type=approval_type,
            entity_type=entity_type,
            entity_id=entity_id,
            requested_reason=requested_reason,
            protected=protected,
        )
        grant = consume_approval_grant(
            db,
            approval_uuid=approved['approval_uuid'],
            requester_user_id=requester.id,
            approval_type=approval_type,
            entity_type=entity_type,
            entity_id=entity_id,
            protected_payload=protected,
            commit=False,
        )

    # Internal compatibility only: existing POS service signatures still carry an
    # approver ID, but it is populated exclusively from the consumed server grant.
    setattr(payload, 'approved_by_user_id', grant['approved_by_user_id'])
    token = set_active_consumed_grant(grant)
    try:
        yield grant
    finally:
        reset_active_consumed_grant(token)
