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

from app.models.entities import CashMovement, PosOrder, Refund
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


def _receipt_check(orders, day, bindings, movements):
    """Owner triage only. POS tender rows cannot certify an Accounting settlement."""
    by_order = defaultdict(list)
    for movement in movements:
        by_order[movement.source_order_id].append(movement)
    seen = set()
    holds = defaultdict(int)
    counts = {key: defaultdict(int) for key in ('chiller', 'ice_cream')}
    for order in orders:
        if order.status in ('draft', 'held', 'voided', 'merged', 'cancelled') and not (
                order.payments or order.refunds or order.paid_amount or by_order[order.id]):
            continue
        try:
            _require(order.business_date == day.isoformat(), 'sale_day')
            categories = _order(order, bindings)
            _require(len(categories) == 1 and len(order.payments) == 1, 'mixed_receipt')
            category = next(iter(categories))
            payment = order.payments[0]
            method = payment.tender_type
            _require(order.primary_tender == method, 'tender')
            if any(r.refund_mode == 'full' for r in order.refunds):
                _require(sum(r.refunded_amount for r in order.refunds) == order.total_amount, 'refund_total')
            _require(payment.order_id == order.id and method in ('cash', 'gcash') and payment.is_cash == (method == 'cash')
                     and payment.accounting_financial_account_id and payment.accounting_financial_account_id > 0
                     and payment.amount_received - payment.change_given == payment.amount_applied
                     and payment.change_given >= 0 and (payment.is_cash or not payment.change_given), 'tender')
            # Refunds must be independently allocated to this exact tender and destination.
            entries = [(payment, order, order.order_no, payment.amount_applied, 'cash_sale', 'in')]
            for refund in order.refunds:
                _require(len(refund.payments) == 1 and refund.order_id == order.id, 'refund_tender')
                payout = refund.payments[0]
                _require(payout.refund_id == refund.id and payout.tender_type == method
                         and payout.is_cash == payment.is_cash
                         and payout.accounting_financial_account_id == payment.accounting_financial_account_id,
                         'refund_tender')
                entries.append((payout, refund, refund.refund_no, payout.amount, 'refund', 'out'))
            cash = by_order[order.id]
            _require(len(cash) == (len(entries) if payment.is_cash else 0), 'cash_movement')
            for row, source, fallback, amount, kind, direction in entries:
                ref = row.reference_no or (fallback if payment.is_cash else None)
                key = ''.join(c for c in (ref or '').upper() if c.isalnum())
                _require(key, 'missing_reference')
                _require(key not in seen, 'duplicate_reference')
                seen.add(key)
                if payment.is_cash:
                    matches = [m for m in cash if m.register_session_id == source.register_session_id
                               and m.register_id == source.register_id and (m.movement_type, m.direction, m.amount, m.reference_no,
                               m.accounting_financial_account_id) == (kind, direction, amount, ref,
                               payment.accounting_financial_account_id)]
                    _require(len(matches) == 1 and (kind != 'cash_sale' or matches[0].event_date == order.business_date),
                             'cash_movement')
            if category in counts:
                counts[category][method] += 1
                if order.refunds:
                    counts[category]['with_refund'] += 1
        except ValueError as error:
            holds[str(error)] += 1
    # No partial figures. Even a clean day is unverified outside the POS.
    return {'sale_day': day.isoformat(), 'observed_at': datetime.now(timezone.utc).isoformat(),
            'holds': dict(holds), 'receipts': {k: dict(v) if v and not holds else None for k, v in counts.items()}}


def read_pos_day(db, day: date, *, receipt_check=False):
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
        if receipt_check:
            movements = db.scalars(select(CashMovement).where(
                CashMovement.source_order_id.in_([o.id for o in orders])).limit(3001)).all()
            if len(movements) > 3000:
                return None
            return _receipt_check(orders, day, bindings, movements)
        return _project(orders, day, revision, bindings)
