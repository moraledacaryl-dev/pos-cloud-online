"""Default-off, exact named staff station narrowing; never grants kitchen.view."""
from __future__ import annotations

import json
import os

from app.models.staff_identity import PosUserStaffLink, StaffIdentity
from app.services.permission_service import operational_role_access

PHYSICAL_STATIONS = ('kitchen', 'cafe', 'bar')
OWNER_STATIONS = ('', *PHYSICAL_STATIONS, 'expo')
DENIAL = 'This ticket station is not assigned to your POS account.'


def enabled() -> bool:
    return os.getenv('POS_KDS_STATION_SCOPE_ENABLED') == 'true'


def owner(user) -> bool:
    # Legacy/custom permission wildcards must not imply an owner bypass.
    return (getattr(user, 'role', None) == 'owner' and user.is_active
            and not user.must_change_password)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate station scope field.')
        result[key] = value
    return result


def _assignments() -> dict[int, tuple[int, frozenset[str]]]:
    raw = json.loads(os.getenv('POS_KDS_STATION_SCOPE_JSON', ''), object_pairs_hook=_unique_object)
    if not isinstance(raw, list) or len(raw) > 200:
        raise ValueError('Invalid station scope list.')
    result = {}
    staff_ids = set()
    for row in raw:
        if not isinstance(row, dict) or set(row) != {'pos_user_id', 'source_staff_id', 'stations'}:
            raise ValueError('Invalid station scope row.')
        uid, sid, stations = row['pos_user_id'], row['source_staff_id'], row['stations']
        if (type(uid) is not int or uid <= 0 or type(sid) is not int or sid <= 0 or
                uid in result or sid in staff_ids or not isinstance(stations, list) or not stations or
                any(type(station) is not str or station not in PHYSICAL_STATIONS for station in stations) or
                len(set(stations)) != len(stations)):
            raise ValueError('Invalid named station assignment.')
        result[uid] = (sid, frozenset(stations))
        staff_ids.add(sid)
    return result


def station_scope(db, user) -> tuple[str, ...] | None:
    """None is legacy/default-off. Empty means no reviewed station assignment."""
    if not enabled():
        return None
    if not user.is_active or user.must_change_password:
        return ()
    if owner(user):
        return OWNER_STATIONS
    try:
        assignment = _assignments().get(user.id)
    except (TypeError, ValueError):
        return ()
    if not assignment:
        return ()
    source_staff_id, requested = assignment
    linked = db.query(PosUserStaffLink).join(
        StaffIdentity, StaffIdentity.id == PosUserStaffLink.staff_identity_id,
    ).filter(PosUserStaffLink.user_id == user.id, StaffIdentity.source_staff_id == source_staff_id,
             StaffIdentity.is_active.is_(True)).first()
    if not linked:
        return ()
    # Respect each primary role's current workspace switch, including combined
    # roles whose union permission alone cannot identify the enabled station.
    role = str(user.role or '').strip().lower()
    if role == 'kitchen':
        eligible = {'kitchen'} if operational_role_access(db, 'kitchen')['tickets'] else set()
    elif role in {'cafe', 'barista'}:
        eligible = {'cafe'} if operational_role_access(db, role)['tickets'] else set()
    elif role == 'kitchen_barista':
        eligible = {station for code, station in (('kitchen', 'kitchen'), ('barista', 'cafe'))
                    if operational_role_access(db, code)['tickets']}
    elif role == 'staff':
        eligible = set()
    else:
        # Manager or existing custom role: this still narrows existing
        # kitchen.view to only the exact named and approved physical stations.
        eligible = set(PHYSICAL_STATIONS)
    return tuple(station for station in PHYSICAL_STATIONS if station in requested & eligible)


def enforce_requested_station(db, user, station: str | None) -> tuple[str, ...] | None:
    scope = station_scope(db, user)
    if scope is not None and not owner(user):
        if (station or '').strip().lower() not in scope:
            raise PermissionError(DENIAL)
    return scope


def restricted_scope(db, user) -> frozenset[str] | None:
    scope = station_scope(db, user)
    return None if scope is None or owner(user) else frozenset(scope)
