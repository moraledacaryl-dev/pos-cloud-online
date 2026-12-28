"""Private POS evidence by original sale day. No ledger or parent publication."""
import json
import os
from collections import defaultdict
from datetime import date, datetime, timezone
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.models.entities import PosOrder, Refund
from app.services.financial_precision import _money


class Binding(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    catalog_item_id: int = Field(gt=0)
    external_sku_id: int | None = Field(gt=0)
    external_menu_item_id: int | None = Field(gt=0)
    item_name_snapshot: str = Field(min_length=1, max_length=255)
    prep_station: str | None = Field(max_length=80)
    category: Literal['chiller', 'ice_cream', 'other']


class Mapping(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    revision: str = Field(pattern=r'^[a-zA-Z0-9._-]{1,64}$')
    first_day: str
    last_day: str
    items: list[Binding] = Field(min_length=1, max_length=2000)


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), 'duplicate_field')
    return result


def _bindings(raw, pin, day):
    _require(0 < len(raw) <= 500_000 and sha256(raw.encode()).hexdigest() == pin, 'mapping_pin')
    mapping = Mapping.model_validate(json.loads(raw, object_pairs_hook=_unique))
    _require(date.fromisoformat(mapping.first_day) <= day <= date.fromisoformat(mapping.last_day), 'mapping_date')
    items = {item.catalog_item_id: item for item in mapping.items}
    _require(len(items) == len(mapping.items), 'ambiguous_mapping')
    return mapping.revision, items


def _payments(rows, field, total):
    _require(rows and all(p.tender_type != 'room_charge' and getattr(p, field) > 0 for p in rows)
             and sum(getattr(p, field) for p in rows) == total, 'payment_mismatch')


def _order(order, bindings):
    _require(order.status == 'paid' and order.balance_due == 0 and order.paid_amount == order.total_amount
             and order.total_amount == order.subtotal_amount > 0, 'unsettled')
    _require(order.tax_amount == order.service_charge_amount == order.discount_amount == 0
             and sum(line.line_total for line in order.lines) == order.total_amount, 'order_adjustment')
    _payments(order.payments, 'amount_applied', order.total_amount)
    lines = {line.id: line for line in order.lines}
    _require(len(lines) == len(order.lines), 'duplicate_line')
    amounts = defaultdict(int)
    for line in order.lines:
        item = bindings.get(line.catalog_item_id)
        _require(item and all(getattr(item, key) == getattr(line, key) for key in
                              ('external_sku_id', 'external_menu_item_id', 'prep_station', 'item_name_snapshot')),
                 'unmapped_line')
        _require(line.quantity > 0 and line.unit_price > 0 and line.discount_amount == 0
                 and line.line_total > 0 and _money(line.quantity * line.unit_price) == line.line_total, 'line_adjustment')
        amounts[item.category] += line.line_total

    quantities, refunded = defaultdict(int), defaultdict(int)
    _require(len({refund.id for refund in order.refunds}) == len(order.refunds), 'duplicate_refund')
    for refund in order.refunds:
        _require(refund.approved_by_user_id and refund.refund_mode in ('lines', 'full')
                 and refund.refunded_amount > 0 and refund.lines, 'unallocated_refund')
        _payments(refund.payments, 'amount', refund.refunded_amount)
        _require(sum(r.refunded_line_total for r in refund.lines) == refund.refunded_amount, 'refund_total')
        for row in refund.lines:
            line = lines.get(row.order_line_id)
            _require(line and line.item_name_snapshot == row.item_name_snapshot and row.quantity > 0
                     and line.unit_price == row.unit_price and row.discount_amount == 0
                     and row.refunded_line_total > 0 and row.refunded_line_total == _money(line.line_total * row.quantity / line.quantity),
                     'unallocated_refund')
            quantities[line.id] += row.quantity
            refunded[line.id] += row.refunded_line_total
            _require(quantities[line.id] <= line.quantity and refunded[line.id] <= line.line_total
                     and (quantities[line.id] != line.quantity or refunded[line.id] == line.line_total),
                     'refund_overlap')
            amounts[bindings[line.catalog_item_id].category] -= row.refunded_line_total
    return amounts


def _project(orders, day, revision, bindings):
    totals = defaultdict(int)
    counts = defaultdict(int)
    holds = []
    for order in orders:
        if order.status in ('draft', 'held', 'voided', 'merged', 'cancelled') and not (
                order.payments or order.refunds or order.paid_amount):
            continue
        try:
            for category, amount in _order(order, bindings).items():
                counts[category] += 1
                totals[category] += int(amount * 100)
        except ValueError as error:
            holds.append({'order_id': order.id, 'reason': str(error)})
    # A single unallocated order may affect either category. Never publish a partial sum.
    return {'sale_day': day.isoformat(), 'mapping_revision': revision, 'holds': holds,
            'observed_at': datetime.now(timezone.utc).isoformat(),
            'categories': {key: {
                'state': 'pending_accounting' if counts[key] and not holds else 'unavailable',
                'pos_net_centavos': totals[key] if counts[key] and not holds else None,
                'verified_centavos': None,
            } for key in ('chiller', 'ice_cream')}}


def read_pos_day(db, day: date):
    """Internal review only. Caller supplies a fresh isolated read session."""
    if os.getenv('POS_CATEGORY_EVIDENCE_ENABLED') != 'true':
        return None
    try:
        revision, bindings = _bindings(os.getenv('POS_CATEGORY_MAP_JSON', ''),
                                       os.getenv('POS_CATEGORY_MAP_SHA256', ''), day)
    except (ValueError, RecursionError):
        return None
    if db.in_transaction() or db.identity_map:
        return None
    with db.begin():
        if db.get_bind().dialect.name == 'postgresql':
            connection = db.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
            connection.exec_driver_sql('SET TRANSACTION READ ONLY')
        orders = db.scalars(select(PosOrder).where(PosOrder.business_date == day.isoformat())
                            .order_by(PosOrder.id).limit(1001).options(
                                selectinload(PosOrder.lines), selectinload(PosOrder.payments),
                                selectinload(PosOrder.refunds).selectinload(Refund.lines),
                                selectinload(PosOrder.refunds).selectinload(Refund.payments))).all()
        if len(orders) > 1000:
            return None
        return _project(orders, day, revision, bindings)
