"""Counts-only, local service projection for the Reception Command Center."""
import hmac
import os
from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from sqlalchemy.orm import Session

from app.core.settings import looks_like_placeholder_secret, settings
from app.db.database import get_db
from app.models.entities import BreakfastDrinkTask, PosOrder
from app.services import breakfast_preparation
from app.services.breakfast_orders import BreakfastUnavailable
from app.services.breakfast_orders import call as breakfast_call
from app.services.pos_service import list_kitchen_lines, today_iso

router = APIRouter()
ACTIVE_LINE_STATES = ('queued', 'acknowledged', 'in_progress', 'ready')
ACTIVE_DRINK_STATES = ('queued', 'in_progress', 'ready')
STATIONS = ('kitchen', 'cafe', 'bar', 'unclassified')


def require_reception_summary(
    request: Request,
    key: str | None = Header(default=None, alias='X-POS-Reception-Key'),
) -> None:
    # A reverse proxy connects from localhost too; refuse forwarded traffic.
    if (
        request.client is None
        or request.client.host not in {'127.0.0.1', '::1'}
        or any(request.headers.get(h, '').strip() for h in ('x-forwarded-for', 'forwarded', 'x-real-ip'))
    ):
        raise HTTPException(404, 'Not found')
    if os.getenv('POS_RECEPTION_SUMMARY_ENABLED', '').lower() != 'true':
        raise HTTPException(503, 'Reception summary unavailable.')
    expected = os.getenv('POS_RECEPTION_SUMMARY_KEY', '').strip()
    existing = {
        settings.secret_key, settings.accounting_integration_secret,
        settings.integration_api_key, settings.inventory_integration_token,
        settings.operations_integration_key, settings.staff_integration_key,
        os.getenv('ACCOUNTING_POS_BREAKFAST_KEY', '').strip(),
    }
    if len(expected) < 32 or looks_like_placeholder_secret(expected) or expected in existing:
        raise HTTPException(503, 'Reception summary unavailable.')
    if not key or not hmac.compare_digest(key.encode(), expected.encode()):
        raise HTTPException(401, 'Invalid Reception service credential.')


def summarize_lines(lines: list[dict]) -> dict:
    """Reuse canonical active KDS lines; discard all ticket/guest content."""
    counts = {
        station: {state: 0 for state in ACTIVE_LINE_STATES}
        for station in STATIONS
    }
    orders: dict[str, set] = {station: set() for station in STATIONS}
    for row in lines:
        state = row.get('kitchen_status')
        if state not in ACTIVE_LINE_STATES:
            raise ValueError('Unexpected active ticket status.')
        station = row.get('prep_station')
        if station not in STATIONS:
            station = 'unclassified'
        order_id = row.get('order_id')
        if order_id is None:
            raise ValueError('Active ticket lacks source order.')
        counts[station][state] += 1
        orders[station].add(order_id)
    return {
        station: {
            'active_lines': sum(counts[station].values()),
            'active_orders': len(orders[station]),
            'line_statuses': counts[station],
        }
        for station in STATIONS
    }


def drink_summary(db: Session, business_date: str) -> dict:
    # A disabled or incomplete configuration is not evidence of no drink tasks.
    if not breakfast_preparation.enabled():
        return {'state': 'disabled'}
    try:
        station = breakfast_preparation.station()
    except ValueError:
        return {'state': 'unavailable'}
    rows = (
        db.query(BreakfastDrinkTask.status)
        .join(PosOrder, BreakfastDrinkTask.order_id == PosOrder.id)
        .filter(
            BreakfastDrinkTask.station == station,
            PosOrder.business_date == business_date,
            PosOrder.status.notin_(['voided', 'cancelled', 'refunded']),
            BreakfastDrinkTask.status.in_(ACTIVE_DRINK_STATES),
        ).all()
    )
    counts = {status: 0 for status in ACTIVE_DRINK_STATES}
    for (status,) in rows:
        counts[status] += 1
    return {'state': 'available', 'station': station, 'task_statuses': counts, 'active_tasks': sum(counts.values())}


@router.get('/operations-summary')
def operations_summary(
    response: Response,
    _authorized: None = Depends(require_reception_summary),
    db: Session = Depends(get_db),
):
    # No business records, audit rows, or user credentials are changed.
    business_date = today_iso()
    try:
        station_counts = summarize_lines(list_kitchen_lines(db, statuses=list(ACTIVE_LINE_STATES)))
    except ValueError:
        raise HTTPException(503, 'Reception summary unavailable.') from None
    drinks = drink_summary(db, business_date)
    response.headers['Cache-Control'] = 'no-store'
    return {
        'observed_at': datetime.now(UTC).isoformat(),
        'business_date': business_date,
        'ticket_scope': 'all_active_kds_lines',
        'stations': station_counts,
        'breakfast_drinks': drinks,
    }


def _planned_slots(service_date: str) -> dict:
    """Only canonical eligible, unreserved planned slots, not all breakfasts."""
    try:
        rows = breakfast_call("plans/" + service_date)
        if not isinstance(rows, list) or len(rows) > 10000:
            raise ValueError
        seen = set()
        counts = {choice: 0 for choice in breakfast_preparation.DRINKS}
        for row in rows:
            ident = row["id"]
            if (type(ident) is not int or ident < 1 or ident in seen
                    or row.get("status") != "planned"
                    or type(row.get("guest_slot")) is not int or not 1 <= row["guest_slot"] <= 100
                    or type(row.get("catalog_item_id")) is not int or row["catalog_item_id"] < 1
                    or not isinstance(row.get("meal_name"), str) or not row["meal_name"].strip()
                    or row.get("drink_choice") not in counts):
                raise ValueError
            seen.add(ident)
            counts[row["drink_choice"]] += 1
        return {"state": "available", "service_date": service_date,
                "pending_planned_slots": len(rows), "drink_choices": counts}
    except (ValueError, TypeError, KeyError, AttributeError, BreakfastUnavailable):
        return {"state": "unavailable", "service_date": service_date}


@router.get('/operations-breakfast-plans')
def operations_breakfast_plans(response: Response, _authorized: None = Depends(require_reception_summary)):
    """Read-only actual pending choices today and tomorrow; no guest/price data."""
    business_date = today_iso()
    tomorrow = (date.fromisoformat(business_date) + timedelta(days=1)).isoformat()
    source_dates = (business_date, tomorrow)
    if os.getenv("POS_RECEPTION_BREAKFAST_PLANS_ENABLED", "").lower() != "true" or not breakfast_preparation.enabled():
        days = [{"state": "disabled", "service_date": day} for day in source_dates]
    else:
        try:
            breakfast_preparation.station()
        except ValueError:
            days = [{"state": "unavailable", "service_date": day} for day in source_dates]
        else:
            days = [_planned_slots(day) for day in source_dates]
    if today_iso() != business_date:
        raise HTTPException(503, "Reception summary unavailable.")
    response.headers["Cache-Control"] = "no-store"
    return {"business_date": business_date, "observed_at": datetime.now(UTC).isoformat(),
            "scope": "eligible_unreserved_planned_slots_only", "days": days}
