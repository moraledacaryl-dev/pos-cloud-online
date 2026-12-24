from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import require_any_permissions, require_permissions
from app.db.database import get_db
from app.schemas.common import InHouseBookingSnapshotCreate, InHouseBookingSnapshotUpdate, RoomChargePostingStatusUpdate
from app.services.approval_guard import consume_protected_approval, reject_legacy_client_approver
from app.services.operations_integration import enqueue_operations_event
from app.services.pos_service import (
    create_in_house_booking_snapshot,
    get_room_charge_posting,
    list_in_house_bookings,
    list_room_charge_postings,
    update_in_house_booking_snapshot,
    update_room_charge_posting_status,
)
from app.services.room_charge_policy import validate_manual_room_charge_evidence, validate_room_charge_status_update

router = APIRouter()


def _publish_room_charge_status(db: Session, posting_id: int, result: dict, target: str, current_user) -> None:
    if target not in {'pending', 'pending_frontdesk_post', 'disputed', 'written_off'}:
        return
    event_type = 'room_charge.pending_frontdesk_post'
    if target in {'disputed', 'written_off'}:
        event_type = 'refund.review_needed'
    room_number = result.get('room_number') or result.get('room') or ''
    title = 'Room charge needs Front Desk posting' if event_type == 'room_charge.pending_frontdesk_post' else 'Room charge needs review'
    enqueue_operations_event(
        db,
        event_type,
        f'room-charge:{posting_id}:{target}',
        title=title,
        summary=f'Room {room_number} • status {target.replace("_", " ")}'.strip(' •'),
        priority='High' if target in {'disputed', 'written_off'} else 'Normal',
        payload={
            'posting_id': posting_id,
            'posting_status': target,
            'room_number': room_number or None,
            'order_id': result.get('order_id'),
        },
        subject_type='room_charge',
        subject_id=posting_id,
        external_user_id=getattr(current_user, 'id', None),
    )


@router.get('')
def room_charge_queue(posting_status: str | None = None, stay_date: str | None = None, room_number: str | None = None, q: str | None = None, limit: int = Query(default=200, ge=1, le=500), db: Session = Depends(get_db), user=Depends(require_any_permissions('room_charges.view', 'orders.manage', 'pos.use'))):
    return list_room_charge_postings(db, posting_status=posting_status, stay_date=stay_date, room_number=room_number, q=q, limit=limit)


@router.get('/in-house-bookings')
def in_house_bookings(stay_date: str | None = None, room_number: str | None = None, q: str | None = None, active_only: bool = True, limit: int = Query(default=200, ge=1, le=500), db: Session = Depends(get_db), user=Depends(require_any_permissions('room_charges.view', 'orders.manage', 'pos.use'))):
    return list_in_house_bookings(db, stay_date=stay_date, room_number=room_number, q=q, active_only=active_only, limit=limit)


@router.post('/in-house-bookings')
def add_in_house_booking(payload: InHouseBookingSnapshotCreate, db: Session = Depends(get_db), user=Depends(require_permissions('room_charges.verify_booking'))):
    try:
        return create_in_house_booking_snapshot(db, payload)
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))


@router.put('/in-house-bookings/{snapshot_id}')
def edit_in_house_booking(snapshot_id: int, payload: InHouseBookingSnapshotUpdate, db: Session = Depends(get_db), user=Depends(require_permissions('room_charges.verify_booking'))):
    try:
        return update_in_house_booking_snapshot(db, snapshot_id, payload)
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))


@router.get('/{posting_id}')
def room_charge_detail(posting_id: int, db: Session = Depends(get_db), user=Depends(require_any_permissions('room_charges.view', 'orders.manage', 'pos.use'))):
    try:
        return get_room_charge_posting(db, posting_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post('/{posting_id}/status')
def room_charge_status(posting_id: int, payload: RoomChargePostingStatusUpdate, db: Session = Depends(get_db), current_user=Depends(require_permissions('room_charges.post_settlement'))):
    try:
        reject_legacy_client_approver(payload)
        current = get_room_charge_posting(db, posting_id)
        validate_room_charge_status_update(current, payload)
        validate_manual_room_charge_evidence(current, payload)
        target = str(payload.posting_status or '').strip().lower().replace(' ', '_')
        approval_type = None
        if target == 'disputed':
            approval_type = 'room_charge_dispute'
        elif target == 'written_off':
            approval_type = 'room_charge_write_off'

        if approval_type:
            with consume_protected_approval(
                db,
                requester=current_user,
                payload=payload,
                approval_type=approval_type,
                entity_type='room_charge',
                entity_id=posting_id,
                requested_reason=payload.dispute_note or payload.note or target,
            ) as grant:
                result = update_room_charge_posting_status(db, posting_id, payload, user_id=getattr(current_user, 'id', None), approved_by_user_id=grant['approved_by_user_id'])
            _publish_room_charge_status(db, posting_id, result, target, current_user)
            return result
        result = update_room_charge_posting_status(db, posting_id, payload, user_id=getattr(current_user, 'id', None), approved_by_user_id=None)
        _publish_room_charge_status(db, posting_id, result, target, current_user)
        return result
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
