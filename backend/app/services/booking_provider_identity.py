"""Preserve native Accounting mirror identity without trusting user labels."""
import json
import re
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from app.models.entities import InHouseBookingSnapshot


def _id(value):
    return isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,19}', value) is not None


def _day(value):
    return isinstance(value, str) and date.fromisoformat(value).isoformat() == value


def _time(value):
    if not isinstance(value, str) or len(value) > 48:
        raise ValueError('Invalid provenance timestamp.')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('Invalid provenance timestamp.')
    return stamp


def _now():
    return datetime.now(timezone.utc)


def unavailable(reason):
    return {'version': 1, 'state': 'unavailable', 'reason': reason}


def _anchor(value):
    if not isinstance(value, dict):
        return None
    identity = value.get('anchor', value)
    if not isinstance(identity, dict):
        return None
    keys = ('property_id', 'booking_id', 'accounting_booking_id')
    account = identity.get('accounting_booking_id')
    if (_id(identity.get('property_id')) and _id(identity.get('booking_id'))
            and type(account) is int and 0 < account <= 2147483647):
        return {k: identity[k] for k in keys}
    return None


def _stored(row):
    raw = getattr(row, 'provider_identity_json', None)
    try:
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('Duplicate provenance key.')
                result[key] = value
            return result

        result = json.loads(raw, object_pairs_hook=unique) if raw and len(raw) <= 4000 else {}
        return result if isinstance(result, dict) else {}
    except (ValueError, TypeError, RecursionError):
        return {}


def _exact(value, now, *, new_response):
    keys = {'version', 'state', 'source', 'property_id', 'booking_id', 'accounting_booking_id',
            'arrival', 'departure', 'mirrored_at', 'retrieved_at'}
    if (not isinstance(value, dict) or set(value) != keys or type(value.get('version')) is not int
            or value['version'] != 1 or value['state'] != 'mirrored_identity'
            or value['source'] != 'accounting_beds24_mirror' or not _anchor(value)):
        return False
    if not _day(value['arrival']) or not _day(value['departure']) or value['arrival'] >= value['departure']:
        return False
    mirrored, retrieved = _time(value['mirrored_at']), _time(value['retrieved_at'])
    # The importer may have a small clock offset. Never allow future source
    # observation relative to its own reported retrieval or a stale mirror.
    if not timedelta(0) <= retrieved - mirrored < timedelta(hours=24):
        return False
    if not timedelta(seconds=-30) <= now - retrieved < timedelta(minutes=5 if new_response else 1440):
        return False
    return timedelta(seconds=-30) <= now - mirrored < timedelta(hours=24)


def from_booking_calendar(booking, *, now):
    identity = booking.get('provider_identity')
    if booking.get('external_source') != 'beds24':
        return unavailable('local_or_other_source')
    try:
        if not _exact(identity, now, new_response=True):
            return unavailable('missing_or_invalid_mirror_identity')
        if (identity['accounting_booking_id'] != booking.get('id')
                or type(booking.get('id')) is not int
                or identity['booking_id'] != booking.get('external_booking_id')
                or identity['arrival'] != booking.get('check_in')
                or identity['departure'] != booking.get('check_out')
                or booking.get('status') not in {'confirmed', 'checked_in'}):
            return unavailable('identity_conflict')
        return dict(identity)
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
        return unavailable('missing_or_invalid_mirror_identity')


def for_calendar(bookings, *, now):
    # Do not certify a mixed-property response. A valid row may coexist with
    # an explicitly unavailable local row, whose provider ID is not used.
    rows = [from_booking_calendar(b, now=now) if isinstance(b, dict)
            else unavailable('missing_or_invalid_mirror_identity') for b in bookings]
    properties = {value['property_id'] for value in rows if value['state'] == 'mirrored_identity'}
    # A purported second property in a malformed/changed proof also holds.
    for b in bookings:
        raw = b.get('provider_identity') if isinstance(b, dict) else None
        if isinstance(raw, dict) and _id(raw.get('property_id')):
            properties.add(raw['property_id'])
    if len(properties) > 1:
        return [unavailable('mixed_property_scope') for _ in rows]
    counts = {}
    for b in bookings:
        raw = b.get('provider_identity') if isinstance(b, dict) else None
        if isinstance(raw, dict) and _id(raw.get('property_id')) and _id(raw.get('booking_id')):
            key = (raw['property_id'], raw['booking_id'])
            counts[key] = counts.get(key, 0) + 1
    return [unavailable('duplicate_provider_identity') if value['state'] == 'mirrored_identity'
            and counts.get((value['property_id'], value['booking_id'])) != 1 else value for value in rows]


def hold_changed_known_bindings(db, identities):
    """An existing native local-booking identity cannot silently change keys."""
    incoming_ids = sorted({v['accounting_booking_id'] for v in identities if v['state'] == 'mirrored_identity'})
    known = {}
    for i in range(0, len(incoming_ids), 100):
        subset = incoming_ids[i:i + 100]
        snapshots = db.scalars(select(InHouseBookingSnapshot).where(
            InHouseBookingSnapshot.provider_accounting_booking_id.in_(subset)).limit(5001)).all()
        if len(snapshots) > 5000:
            return [unavailable('binding_history_unavailable') if v['state'] == 'mirrored_identity' else v
                    for v in identities]
        for row in snapshots:
            anchor = _anchor(_stored(row))
            key = row.provider_accounting_booking_id
            known.setdefault(key, set()).add(
                (anchor['property_id'], anchor['booking_id'], anchor['accounting_booking_id'])
                if anchor and anchor['accounting_booking_id'] == key else None
            )
    output = []
    for value in identities:
        if value['state'] == 'mirrored_identity':
            old = known.get(value['accounting_booking_id'])
            exact = (value['property_id'], value['booking_id'], value['accounting_booking_id'])
            if old and old != {exact}:
                value = unavailable('changed_binding')
        output.append(value)
    return output



def persist(row, incoming, *, now):
    old = _stored(row)
    anchor = _anchor(old)
    proposed = _anchor(incoming) if incoming.get('state') == 'mirrored_identity' else None
    if anchor and proposed and anchor != proposed:
        next_value = unavailable('changed_binding')
    elif proposed:
        # Protect against older response replay even after an unavailable
        # response or manual edit. Keep previous anchor timestamps internally.
        try:
            prior_mirror = old.get('mirrored_at') or old.get('anchor_mirrored_at')
            prior_retrieved = old.get('retrieved_at') or old.get('anchor_retrieved_at')
            if ((prior_mirror and _time(incoming['mirrored_at']) < _time(prior_mirror))
                    or (prior_retrieved and _time(incoming['retrieved_at']) < _time(prior_retrieved))):
                next_value = unavailable('older_mirror')
            else:
                next_value = incoming
        except (ValueError, TypeError, KeyError):
            next_value = unavailable('changed_binding')
    else:
        next_value = incoming
    if next_value.get('state') != 'mirrored_identity' and anchor:
        next_value = {**next_value, 'anchor': anchor,
                      'anchor_mirrored_at': old.get('mirrored_at') or old.get('anchor_mirrored_at'),
                      'anchor_retrieved_at': old.get('retrieved_at') or old.get('anchor_retrieved_at')}
    row.provider_identity_json = json.dumps(next_value, sort_keys=True, separators=(',', ':'))
    if anchor:
        row.provider_accounting_booking_id = anchor['accounting_booking_id']
    elif next_value.get('state') == 'mirrored_identity':
        row.provider_accounting_booking_id = next_value['accounting_booking_id']


def invalidate(row, reason):
    persist(row, unavailable(reason), now=_now())


def snapshot_identity(row, *, now=None):
    now = now or _now()
    value = _stored(row)
    if value.get('state') == 'unavailable':
        return unavailable(value.get('reason') if isinstance(value.get('reason'), str) else 'unknown_legacy')
    try:
        if (_exact(value, now, new_response=False) and row.source == 'accounting_booking_sync'
                and row.is_active and row.beds24_booking_id == value['booking_id']
                and row.provider_accounting_booking_id == value['accounting_booking_id']
                and row.arrival_date == value['arrival'] and row.departure_date == value['departure']
                and row.booking_status in {'confirmed', 'checked_in'}):
            return dict(value)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        pass
    if value:
        return unavailable('stale_or_changed_snapshot')
    if isinstance(row.beds24_booking_id, str) and row.beds24_booking_id.startswith('accounting:'):
        return unavailable('local_fallback')
    return unavailable('unknown_legacy')


def public_snapshot_identity(row):
    """Staff already see the legacy reference; do not widen identifier exposure."""
    result = snapshot_identity(row)
    return {key: result[key] for key in ('version', 'state', 'source', 'reason', 'mirrored_at') if key in result}



def selected_booking_reference(snapshot, client_reference):
    """A snapshot's existing reference always wins over caller input.

    The legacy string is kept for display, not upgraded into canonical provider
    identity. A client cannot override a fresh proven snapshot's identity.
    """
    if snapshot is None:
        return client_reference
    current = snapshot_identity(snapshot)
    if current['state'] == 'mirrored_identity' and client_reference not in (None, '', current['booking_id']):
        raise ValueError('Selected booking reference changed; refresh the booking snapshot.')
    return snapshot.beds24_booking_id or client_reference
