from __future__ import annotations

TERMINAL_ROOM_CHARGE_STATUSES = {
    'settled_at_frontdesk',
    'written_off',
    'rejected',
    'cancelled',
}


def _clean(value) -> str:
    return str(value or '').strip()


def validate_room_charge_status_update(current: dict, payload) -> None:
    """Fail fast on status updates that would destroy front-desk traceability.

    The state-transition graph remains owned by the POS service. This policy adds
    evidence requirements for financially meaningful room-charge outcomes.
    """
    current_status = _clean(current.get('posting_status')).lower().replace(' ', '_')
    target_status = _clean(getattr(payload, 'posting_status', None)).lower().replace(' ', '_')

    if current_status in TERMINAL_ROOM_CHARGE_STATUSES and target_status == current_status:
        raise ValueError('Finalized room-charge records are immutable. Create a corrective workflow instead of editing the final record.')

    supplied_reference = getattr(payload, 'beds24_posting_reference', None)
    reference = _clean(supplied_reference if supplied_reference is not None else current.get('beds24_posting_reference'))
    rejected_reason = _clean(getattr(payload, 'rejected_reason', None)) or _clean(current.get('rejected_reason'))
    dispute_note = _clean(getattr(payload, 'dispute_note', None)) or _clean(current.get('dispute_note'))
    note = _clean(getattr(payload, 'note', None)) or _clean(current.get('note'))

    if target_status == 'posted_to_beds24' and not reference:
        raise ValueError('Beds24 posting reference is required before a room charge can be marked posted.')

    if target_status == 'rejected' and not rejected_reason:
        raise ValueError('Rejected room charges require a rejection reason.')

    if target_status == 'disputed' and not dispute_note:
        raise ValueError('Disputed room charges require a dispute note.')

    if target_status == 'written_off' and not note:
        raise ValueError('Written-off room charges require a clear write-off note.')

    if target_status == 'settled_at_frontdesk':
        if not reference:
            raise ValueError('A room charge cannot be settled without a Beds24 posting reference.')
        if current_status == 'disputed' and not _clean(current.get('posted_to_beds24_at')):
            raise ValueError('A disputed charge that was never confirmed posted cannot be settled. Resolve it through rejection/write-off or confirm posting first.')
        later_payment_status = _clean(getattr(payload, 'later_payment_status', None))
        if later_payment_status and later_payment_status.lower() != 'settled':
            raise ValueError('Front-desk settlement must use later_payment_status="settled".')


def validate_checkout_folio_identity(db, order, payments, permissions):
    """Server-side equivalent of the checkout picker; no client-only verification."""
    from app.models.entities import InHouseBookingSnapshot

    def norm(value):
        return str(value or '').strip().casefold()

    supervisor = '*' in permissions or 'settings.manage' in permissions
    business_date = order.get('business_date')
    for payment in payments:
        if norm(payment.tender_type) != 'room_charge':
            continue
        snapshot_id = payment.room_charge_booking_snapshot_id
        if not snapshot_id:
            if not supervisor:
                raise ValueError('Choose a verified in-house booking or ask Reception before charging.')
            if not all(norm(value) for value in (
                payment.room_charge_room_number, payment.room_charge_guest_label,
                payment.room_charge_booking_date, payment.room_charge_note,
            )):
                raise ValueError('Manual room charge needs the verified room, guest, stay date and Reception confirmation note.')
            if payment.room_charge_booking_date != business_date:
                raise ValueError('Manual room charge stay date must match the order business date.')
            continue

        snapshot = (db.query(InHouseBookingSnapshot).filter_by(id=int(snapshot_id))
                    .with_for_update().first())
        if (not snapshot or not snapshot.is_active or snapshot.stay_date != business_date
                or norm(snapshot.booking_status) in {'checked_out', 'cancelled', 'canceled'}
                or not norm(snapshot.room_number) or not norm(snapshot.guest_label or snapshot.guest_name)):
            raise ValueError('Selected booking is no longer valid for this order. Ask Reception to confirm.')
        for supplied, actual in (
            (payment.room_charge_room_number, snapshot.room_number),
            (payment.room_charge_guest_label, snapshot.guest_label or snapshot.guest_name),
            (payment.room_charge_booking_date, snapshot.stay_date),
            (payment.room_charge_beds24_booking_id, snapshot.beds24_booking_id),
        ):
            if norm(supplied) and norm(supplied) != norm(actual):
                raise ValueError('Selected booking details changed. Refresh bookings and choose the verified guest again.')
        # Use the actual snapshot instead of unchecked client text.
        payment.room_charge_room_number = snapshot.room_number
        payment.room_charge_guest_label = snapshot.guest_label or snapshot.guest_name
        payment.room_charge_booking_date = snapshot.stay_date
        payment.room_charge_beds24_booking_id = snapshot.beds24_booking_id

def validate_manual_room_charge_evidence(current, payload):
    """Manual confirmation records evidence, never initiates a PMS/payment action."""
    from datetime import date

    target = _clean(payload.posting_status).lower().replace(' ', '_')
    if getattr(payload, 'posted_to_beds24_at', None) and target != 'posted_to_beds24':
        raise ValueError('Posting confirmation time cannot be added to another status action.')
    if target != 'settled_at_frontdesk':
        return
    if not _clean(current.get('posted_to_beds24_at')):
        raise ValueError('Reception must confirm actual Beds24 posting before settlement.')
    raw_date = _clean(getattr(payload, 'payment_date', None))
    try:
        date.fromisoformat(raw_date)
    except ValueError as exc:
        raise ValueError('Enter the actual payment date confirmed by Reception.') from exc
    if not _clean(getattr(payload, 'note', None)):
        raise ValueError('Enter the payment receipt or settlement confirmation reference in the note.')
