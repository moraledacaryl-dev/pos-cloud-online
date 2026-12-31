"""Read-only owner checks for the restricted Reception lane. Never return guest payloads."""
from fastapi import HTTPException

from app.api import reception_breakfast as lane
from app.core.settings import settings
from app.models.entities import Register, User
from app.models.staff_identity import PosUserStaffLink, StaffIdentity
from app.services import breakfast_preparation as prep
from app.services.breakfast_orders import BreakfastUnavailable, Choice
from app.services.kds_station_scope import owner
from app.services.order_pricing_domain import validated_modifier_total
from app.services.pos_service import normalize_kds_station, today_iso


def _people(db, ids):
    # Include login-only candidates even before an allowlist exists. Never infer access from department.
    rows = db.query(User.id, User.username, User.role, User.is_active, User.must_change_password,
                    StaffIdentity.display_name, StaffIdentity.source_staff_id, StaffIdentity.is_active.label('linked')).outerjoin(
        PosUserStaffLink, PosUserStaffLink.user_id == User.id).outerjoin(
        StaffIdentity, StaffIdentity.id == PosUserStaffLink.staff_identity_id).filter(
        (User.role == 'staff') | User.id.in_(ids)).order_by(User.username)
    return [{
        'login': row.username, 'listed': row.id in ids,
        'active_staff': row.role == 'staff' and row.is_active,
        'staff_name': row.display_name if row.linked and row.source_staff_id > 0 else None,
        'password_pending': row.must_change_password,
    } for row in rows]


def _booking_check(day, kitchen):
    # The read service exposes Accounting booking IDs. Reservation keys require a write.
    try:
        rows = lane.call('allowances/' + day)
        if not isinstance(rows, list):
            raise ValueError
        seen = set()
        matched = False
        for row in rows:
            booking = row['booking_id']
            count = row['included_count']
            available = row['available_included_slots']
            if (row['confirmed'] is not True or row['service_date'] != day or
                    type(booking) is not int or booking <= 0 or booking in seen or
                    type(count) is not int or not 0 <= count <= 100 or not isinstance(row['plans'], list)
                    or not isinstance(available, list) or any(type(s) is not int or not 1 <= s <= count for s in available)
                    or len(set(available)) != len(available)):
                raise ValueError
            seen.add(booking)
            slots = set()
            for plan in row['plans']:
                slot = plan['guest_slot']
                if (type(slot) is not int or not 1 <= slot <= 100 or slot in slots or
                        plan['status'] not in {'planned', 'reserved', 'ticketed', 'cancelled'}):
                    raise ValueError
                slots.add(slot)
                if slot > count or plan['status'] != 'planned':
                    continue
                choice = Choice(guest_slot=slot, charge_kind='included', catalog_item_id=plan['catalog_item_id'],
                                note=plan['note'], drink_choice=plan['drink_choice'], plan_revision=plan['revision'])
                if slot not in available or not choice.plan_revision:
                    return 'Review conflicting guest slots in Accounting'
                if (not choice.drink_choice or choice.catalog_item_id not in kitchen
                        or plan['meal_name'] != kitchen[choice.catalog_item_id]):
                    return 'Review saved meal and drink mappings'
                matched = True
        if today_iso() != day:
            return 'Day changed. Check again'
        if not seen:
            return 'No confirmed booking to verify'
        return 'Booking IDs and pending meals match' if matched else 'Confirmed booking · no pending included plan'
    except (BreakfastUnavailable, ValueError, TypeError, KeyError):
        return 'Unavailable or invalid for today'


def _register_checks(db, ids, checks):
    checks['Manila shift'] = 'Check register first'
    try:
        register_id = lane.configured_register()
    except ValueError:
        checks['Register'] = 'Breakfast register missing or invalid'
        return
    register = db.query(Register.name).filter_by(id=register_id, is_active=True).first()
    if not register:
        checks['Register'] = 'Check missing or inactive register'
        return
    checks['Register'] = register.name
    try:
        session = lane.named_session(db, register_id)
    except HTTPException:
        checks['Manila shift'] = 'Check today’s named open shift'
        return
    opener = db.query(User.id).filter_by(id=session.opened_by_user_id, is_active=True, must_change_password=False).first()
    if not ids or not opener or opener.id in ids:
        checks['Manila shift'] = 'Verify independent shift opener'
    else:
        checks['Manila shift'] = session.shift_name


def check_setup(db, user):
    if not owner(user):
        raise HTTPException(403, 'Owner access required.')
    day = today_iso()
    checks = {'Reception sending': 'On' if lane.enabled() else 'Off',
              'Breakfast planning': 'On' if prep.enabled() else 'Off'}
    try:
        ids = lane.named_ids()
    except (ValueError, TypeError):
        ids = set()
    people = _people(db, ids)
    checks['Named list'] = ('Missing or invalid' if not ids else
                            'Login missing' if sum(p['listed'] for p in people) != len(ids)
                            else 'See individual checks')
    _register_checks(db, ids, checks)
    try:
        checks['Drink station'] = {'cafe': 'Café', 'bar': 'Bar'}[prep.configured_station()]
    except ValueError:
        checks['Drink station'] = 'Check Café or Bar configuration'
    meals = prep.eligible_meals(db)
    kitchen = {}
    for meal in meals:
        if not (meal.prep_station or meal.module_slug) or normalize_kds_station(meal.prep_station or meal.module_slug) != 'kitchen':
            continue
        try:
            validated_modifier_total(meal.display_name, meal.modifier_groups_json, [])
        except ValueError:
            continue
        kitchen[meal.id] = meal.display_name
    checks['Kitchen menu'] = ('No eligible breakfast meals' if not meals else
                              'Check food routing and options' if len(kitchen) != len(meals) else 'Kitchen routing matches')
    if settings.business_timezone != 'Asia/Manila':
        checks['Manila shift'] = 'Check POS time zone'
        checks['Accounting'] = 'Check POS time zone'
    elif lane.enabled() and prep.enabled():
        checks['Accounting'] = _booking_check(day, kitchen)
    else:
        checks['Accounting'] = 'Unchecked while a switch is off'
    return {'day': day, 'checks': checks, 'people': people}
