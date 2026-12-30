"""Default-off Reception entry for sending saved, included breakfast plans only."""
import json
import os

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.database import get_db
from app.models.entities import Register, RegisterSession
from app.models.staff_identity import PosUserStaffLink, StaffIdentity
from app.services import breakfast_preparation as prep
from app.services.breakfast_orders import (
    BreakfastCreate,
    BreakfastPlanChanged,
    BreakfastQuoteChanged,
    BreakfastUnavailable,
    call,
    create_breakfast_order,
)
from app.services.pos_service import today_iso

router = APIRouter()


class PlanSelection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    guest_slot: StrictInt = Field(ge=1, le=100)
    revision: StrictInt = Field(ge=1)


class SendPlans(BaseModel):
    model_config = ConfigDict(extra='forbid')
    client_request_id: str
    expected_session_id: StrictInt = Field(gt=0)
    booking_id: StrictInt = Field(gt=0)
    service_date: str
    choices: list[PlanSelection] = Field(min_length=1, max_length=100)


def enabled():
    return os.getenv('POS_RECEPTION_BREAKFAST_ENABLED') == 'true'


def named_ids():
    ids = json.loads(os.getenv('POS_RECEPTION_BREAKFAST_USER_IDS', '[]'))
    if (not isinstance(ids, list) or not ids or
            any(type(i) is not int or not 0 < i <= 2147483647 for i in ids) or len(set(ids)) != len(ids)):
        raise ValueError
    return set(ids)


def configured_register():
    register_id = int(os.getenv('POS_RECEPTION_BREAKFAST_REGISTER_ID', '0'))
    if not 0 < register_id <= 2147483647:
        raise ValueError
    return register_id


def named_session(db, register_id, *, lock=False):
    query = db.query(RegisterSession).join(Register).filter(
        Register.id == register_id, Register.is_active.is_(True),
        RegisterSession.status == 'open')
    if lock:
        query = query.with_for_update(of=RegisterSession).populate_existing()
    sessions = query.limit(2).all()
    if (len(sessions) != 1 or sessions[0].business_date != today_iso() or
            not (sessions[0].shift_name or '').strip() or not sessions[0].opened_by_user_id):
        raise HTTPException(409, 'Ask the owner to review the current named breakfast shift.')
    return sessions[0]


def scope(db, user, *, lock=False):
    # Explicit local POS IDs, never a department-wide or inherited grant.
    if (not enabled() or
            user.role != 'staff' or not user.is_active or user.must_change_password):
        raise HTTPException(403, 'Reception breakfast access is not active.')
    try:
        ids = named_ids()
        register_id = configured_register()
    except (ValueError, TypeError):
        raise HTTPException(403, 'Reception breakfast access is not configured.') from None
    if user.id not in ids or not db.query(PosUserStaffLink).join(
            StaffIdentity, StaffIdentity.id == PosUserStaffLink.staff_identity_id).filter(
            PosUserStaffLink.user_id == user.id, StaffIdentity.is_active.is_(True)).first():
        raise HTTPException(403, 'Reception breakfast access is not active.')
    if not prep.enabled():
        raise HTTPException(503, 'Breakfast planning is not active.')
    try:
        prep.station()
    except ValueError as exc:
        raise HTTPException(503, 'Breakfast preparation station is not available.') from exc
    return named_session(db, register_id, lock=lock)


def allowances(day):
    rows = call('allowances/' + day)
    if not isinstance(rows, list):
        raise BreakfastUnavailable('Breakfast list is unavailable.')
    return [row for row in rows if row.get('confirmed') is True and row.get('service_date') == day]


def included_plans(room):
    return [p for p in room.get('plans', [])
            if 1 <= p['guest_slot'] <= room['included_count'] and
            p['status'] in {'planned', 'reserved', 'ticketed'}]


@router.get('/plans')
def read_plans(db: Session = Depends(get_db), user=Depends(get_current_user)):
    session = scope(db, user)
    day = today_iso()
    try:
        rooms = []
        for room in allowances(day):
            plans = [{'guest_slot': p['guest_slot'], 'revision': p['revision'],
                      'meal_name': p['meal_name'], 'drink_choice': p['drink_choice'],
                      'status': p['status']} for p in included_plans(room)]
            if plans:
                rooms.append({'booking_id': room['booking_id'], 'room_name': room.get('room_name'),
                              'plans': plans})
        return {'service_date': day, 'shift': session.shift_name, 'session_id': session.id, 'rooms': rooms}
    except (BreakfastUnavailable, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(503, 'Confirmed breakfast plans are unavailable.') from exc


@router.post('/send')
def send_plans(payload: SendPlans, db: Session = Depends(get_db), user=Depends(get_current_user)):
    session = scope(db, user, lock=True)
    if payload.expected_session_id != session.id:
        raise HTTPException(409, 'The breakfast shift changed. Ask the authorized cashier or owner to reconcile the saved request.')
    if payload.service_date != today_iso():
        raise HTTPException(409, 'Only today’s saved breakfast plans can be sent.')
    if len({row.guest_slot for row in payload.choices}) != len(payload.choices):
        raise HTTPException(422, 'Choose each included guest only once.')
    try:
        rooms = [room for room in allowances(payload.service_date) if room['booking_id'] == payload.booking_id]
        if len(rooms) != 1:
            raise HTTPException(409, 'The confirmed room is not available.')
        known = {p['guest_slot']: p for p in included_plans(rooms[0])}
        choices = []
        for selected in payload.choices:
            p = known.get(selected.guest_slot)
            if not p or p['revision'] != selected.revision:
                raise HTTPException(409, 'Breakfast plan changed. Refresh before sending.')
            # Reserved/ticketed plans can only succeed as exact original UUID
            # replays: Accounting owns its unique guest slots and request hash.
            choices.append({'guest_slot': p['guest_slot'], 'charge_kind': 'included',
                            'catalog_item_id': p['catalog_item_id'], 'note': p['note'],
                            'drink_choice': p['drink_choice'], 'plan_revision': p['revision']})
        canonical = BreakfastCreate(client_request_id=payload.client_request_id,
                                    register_session_id=session.id, booking_id=payload.booking_id,
                                    service_date=payload.service_date, choices=choices)
        result = create_breakfast_order(db, canonical, user.id, gateway=call)
        return {'order_no': result['order_no'], 'status': 'sent'}
    except (BreakfastPlanChanged, BreakfastQuoteChanged) as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    except BreakfastUnavailable as exc:
        db.rollback()
        raise HTTPException(503, str(exc)) from exc
    except (ValueError, KeyError, TypeError) as exc:
        db.rollback()
        raise HTTPException(400, 'Breakfast could not be sent. Check the original request before retrying.') from exc
