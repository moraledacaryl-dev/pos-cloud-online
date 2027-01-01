"""Immutable user-entered room posting lead. Never a confirmed PMS posting."""
import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select

from app.models.entities import RoomChargePosting, SyncOutboxEvent, User
from app.services import booking_provider_identity
from app.services.permission_service import get_user_permission_keys

EVENT = 'room_charge.manual_posting_assertion'
REVIEW_PATH = '/integrations/pos-review/room-charge'


def _ref(value):
    if not isinstance(value, str) or value != value.strip() or not re.fullmatch(
        r'[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,119}', value
    ):
        return None
    return re.sub(r'[^A-Za-z0-9]', '', value).upper()


def _digest(reference):
    return hashlib.sha256(_ref(reference).encode()).hexdigest()


def _json(value):
    def unique(pairs):
        data = {}
        for k, v in pairs:
            if k in data:
                raise ValueError('Conflicting assertion evidence.')
            data[k] = v
        return data
    data = json.loads(value, object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError('Conflicting assertion evidence.')
    return data


def _stamp(value):
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('Unverified posting timestamp.')
    return stamp


def _centavos(value):
    n = Decimal(str(value)) * 100
    if not n.is_finite() or not 0 < n <= 999_999_999 or n != n.to_integral_value():
        raise ValueError('Invalid positive charge evidence.')
    return int(n)


def _original(db, posting_id):
    return db.scalars(select(SyncOutboxEvent).where(
        SyncOutboxEvent.idempotency_key == f'room_charge.request_created:{posting_id}',
        SyncOutboxEvent.event_type == 'room_charge.request_created',
        SyncOutboxEvent.aggregate_type == 'room_charge_posting',
        SyncOutboxEvent.aggregate_id == posting_id,
    )).first()


def _related_conflict(db, row, reference):
    # A manual reference is not a globally authenticated provider identifier.
    # Conservatively hold spelling/punctuation twins, even historical rows.
    col = RoomChargePosting.beds24_posting_reference
    for sep in (' ', '.', '_', ':', '/', '-'):
        col = func.replace(col, sep, '')
    duplicate = db.scalars(select(RoomChargePosting.id).where(
        RoomChargePosting.id != row.id, func.upper(col) == _ref(reference),
    ).limit(1)).first()
    reversal = db.scalars(select(RoomChargePosting.id).where(
        RoomChargePosting.id != row.id, RoomChargePosting.order_id == row.order_id,
        RoomChargePosting.charge_amount < 0,
    ).limit(1)).first()
    return bool(duplicate or reversal)


def _authorized(db, user_id):
    if type(user_id) is not int or user_id <= 0:
        return None
    actor = db.get(User, user_id)
    if (not actor or not actor.is_active or actor.must_change_password
            or not isinstance(actor.username, str) or not actor.username.strip()):
        return None
    keys = get_user_permission_keys(db, actor, commit=False)
    return actor if 'room_charges.post_settlement' in keys or '*' in keys else None


def existing(db, row):
    rows = db.scalars(select(SyncOutboxEvent).where(
        SyncOutboxEvent.event_type == EVENT, SyncOutboxEvent.aggregate_type == 'room_charge_posting',
        SyncOutboxEvent.aggregate_id == row.id,
    ).limit(2)).all()
    if len(rows) > 1:
        raise ValueError('Conflicting manual posting assertions. Review the original record.')
    return rows[0] if rows else None


def preserve_existing(db, row, payload, status, actor_id):
    event = existing(db, row)
    if not event:
        return False
    data = _json(event.payload_json)
    reference = data.get('user_entered_reference')
    if (not _ref(reference) or row.beds24_posting_reference != reference
            or (payload.beds24_posting_reference is not None
                and payload.beds24_posting_reference.strip() != reference)):
        raise ValueError('Manual posting assertion is immutable. Review the original reference.')
    if payload.posted_to_beds24_at not in (None, '', row.posted_to_beds24_at_text):
        raise ValueError('Manual posting assertion time is immutable.')
    if status == row.posting_status == 'posted_to_beds24':
        if (not _authorized(db, actor_id) or actor_id != data.get('actor_user_id')
                or payload.posted_to_beds24_at not in (None, '', row.posted_to_beds24_at_text)):
            raise ValueError('Manual posting assertion actor or time changed. Review the original reference.')
        # Explicit retry of the original status action is read-only.
        return True
    return False


def _original_identity_matches(value, bound):
    """Documentary identity must remain the original native binding, not a later reassignment."""
    try:
        retrieved = _stamp(value['retrieved_at'])
        return (
            booking_provider_identity._exact(value, retrieved, new_response=False)
            and all(value[k] == bound[k] for k in (
                'property_id', 'booking_id', 'accounting_booking_id', 'arrival', 'departure',
            ))
            and _stamp(value['mirrored_at']) <= _stamp(bound['mirrored_at'])
            and retrieved <= _stamp(bound['retrieved_at'])
        )
    except (AttributeError, ValueError, KeyError, TypeError, OverflowError):
        return False


def prepare(db, row, payload, actor_id, *, now=None):
    """Only new positive canonical snapshot transitions emit a documentary lead."""
    now = now or datetime.now(timezone.utc)
    try:
        if row.posting_status != 'pending_frontdesk_post' or row.beds24_posting_reference or row.posted_to_beds24_at_text:
            return None, 'not_original_pending_transition'
        actor = _authorized(db, actor_id)
        if actor is None:
            return None, 'posting_actor_unverified'
        reference = (payload.beds24_posting_reference or '').strip()
        if not _ref(reference):
            return None, 'manual_reference_unverified'
        if _related_conflict(db, row, reference):
            return None, 'competing_reference_or_reversal'
        if not row.booking_snapshot or not row.order:
            return None, 'snapshot_missing'
        snapshot = row.booking_snapshot
        identity = booking_provider_identity.snapshot_identity(snapshot, now=now)
        if (identity['state'] != 'mirrored_identity' or row.beds24_booking_id != identity['booking_id']
                or row.booking_snapshot_id != snapshot.id or row.booking_date != snapshot.stay_date
                or row.room_number != snapshot.room_number):
            return None, 'snapshot_provenance_unavailable'
        original = _original(db, row.id)
        if not original:
            return None, 'original_receipt_missing'
        initial = _json(original.payload_json)
        old = initial.get('room_charge_posting') or {}
        old_snapshot = old.get('booking_snapshot') or {}
        old_identity = initial.get('original_provider_identity') or {}
        amount = _centavos(row.charge_amount)
        if (old.get('id') != row.id or old.get('posting_uuid') != row.posting_uuid
                or old.get('booking_snapshot_id') != row.booking_snapshot_id
                or old.get('beds24_booking_id') != row.beds24_booking_id
                or old.get('booking_date') != row.booking_date or old.get('service_date') != row.service_date
                or old.get('posting_status') != 'pending_frontdesk_post' or old.get('beds24_posting_reference')
                or _centavos(old.get('charge_amount')) != amount
                or initial.get('reverses_source_id') is not None
                or (initial.get('order') or {}).get('order_no') != row.order.order_no
                or old_snapshot.get('id') != snapshot.id or old_snapshot.get('beds24_booking_id') != identity['booking_id']
                or not _original_identity_matches(old_identity, identity)):
            return None, 'original_snapshot_provenance_unavailable'
        digest = _digest(reference)
        key = f'{EVENT}:{digest}'
        if db.scalars(select(SyncOutboxEvent.id).where(SyncOutboxEvent.idempotency_key == key).limit(1)).first():
            return None, 'assertion_reference_already_used'
        return {
            'version': 1, 'event_type': EVENT, 'assertion_state': 'unverified_manual_reference',
            'external_id': 'manual-room-charge:' + digest,
            'original_external_id': 'room-charge:' + row.posting_uuid,
            'original_posting_id': row.id, 'posting_uuid': row.posting_uuid,
            'order_no': row.order.order_no, 'service_date': row.service_date,
            'gross_centavos': amount, 'booking_snapshot_id': snapshot.id,
            'provider_identity': identity, 'initial_mirrored_at': old_identity['mirrored_at'],
            'user_entered_reference': reference, 'actor_user_id': actor.id,
            'actor_username': actor.username, 'asserted_at': now.isoformat(),
        }, None
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError):
        return None, 'assertion_evidence_invalid'


def key_for(data):
    expected = 'manual-room-charge:' + _digest(data['user_entered_reference'])
    if data.get('external_id') != expected:
        raise ValueError('Manual posting assertion identity changed.')
    return EVENT + ':' + expected.split(':', 1)[1]


def wait_for_original(db, event):
    if event.event_type != EVENT:
        return False
    original = _original(db, event.aggregate_id)
    return original is not None and original.status != 'synced'


def verify_delivery(db, event, data):
    original = _original(db, event.aggregate_id)
    row = db.get(RoomChargePosting, event.aggregate_id)
    try:
        current = booking_provider_identity.snapshot_identity(row.booking_snapshot) if row and row.booking_snapshot else {}
        bound = data.get('provider_identity') or {}
        initial = _json(original.payload_json) if original else {}
        original_snapshot = (initial.get('room_charge_posting') or {}).get('booking_snapshot') or {}
        old_identity = initial.get('original_provider_identity') or {}
        if (not original or original.status != 'synced' or not row
                or current.get('state') != 'mirrored_identity'
                or not _original_identity_matches(old_identity, bound)
                or old_identity.get('mirrored_at') != data.get('initial_mirrored_at')
                or original_snapshot.get('id') != data.get('booking_snapshot_id')
                or any(current.get(k) != bound.get(k) for k in ('property_id', 'booking_id', 'accounting_booking_id', 'arrival', 'departure'))
                or _stamp(current.get('mirrored_at')) < _stamp(bound.get('mirrored_at'))
                or data.get('event_type') != EVENT or data.get('version') != 1
                or data.get('assertion_state') != 'unverified_manual_reference'
                or event.aggregate_type != 'room_charge_posting' or event.idempotency_key != key_for(data)
                or row.id != data.get('original_posting_id')
                or data.get('original_external_id') != 'room-charge:' + row.posting_uuid
                or row.booking_snapshot_id != data.get('booking_snapshot_id')
                or row.service_date != data.get('service_date') or not row.order
                or row.order.order_no != data.get('order_no')
                or _centavos(row.charge_amount) != data.get('gross_centavos')
                or row.posting_uuid != data.get('posting_uuid') or row.posted_by_user_id != data.get('actor_user_id')
                or row.beds24_posting_reference != data.get('user_entered_reference')
                or row.posting_status not in {'posted_to_beds24', 'settled_at_frontdesk'}
                or _related_conflict(db, row, data['user_entered_reference'])):
            raise ValueError()
    except (AttributeError, ValueError, KeyError, TypeError):
        raise ValueError('Manual posting assertion held for missing or changed original evidence.') from None


def public_payload(event):
    if event.event_type == EVENT:
        return '{"state":"private_unverified_manual_posting_assertion"}'
    if event.event_type == 'room_charge.request_created':
        try:
            data = _json(event.payload_json)
            if 'original_provider_identity' in data:
                data.pop('original_provider_identity')
                return json.dumps(data, ensure_ascii=False, separators=(',', ':'))
        except (ValueError, TypeError, RecursionError):
            return '{}'
    return event.payload_json
