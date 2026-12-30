"""Private Chiller settlement candidates, never Accounting posting proof.

Only called from the existing repeatable-read POS category evidence reader.
Preserve source order/payment/receipt identity across cash, online and refunds;
there is deliberately no endpoint, parent projection, or ledger write.
"""
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select

from app.models.entities import SyncOutboxEvent
from app.services.category_sales_evidence import _order, _receipt_check, _require, _unique
from app.services.pos_service import utc_iso

ZONE = ZoneInfo('Asia/Manila')


def _identity(value):
    _require(isinstance(value, str) and 0 < len(value) <= 150 and value.isprintable()
             and value.strip() == value, 'invalid_identity')
    return value


def _positive_id(value):
    _require(type(value) is int and value > 0, 'invalid_id')
    return value


def _cents(value):
    _require(type(value) in (Decimal, int), 'invalid_amount')
    cents = Decimal(value) * 100
    _require(cents.is_finite() and 0 < cents <= 10_000_000_000
             and cents == cents.to_integral_value(), 'invalid_amount')
    return int(cents)


def _match(payload, row, fields):
    _require(isinstance(payload, dict), 'snapshot')
    for field in fields:
        expected = getattr(row, field)
        _require(field in payload and payload[field] == expected and
                 (type(payload[field]) is type(expected) or
                  (type(expected) is Decimal and type(payload[field]) in (int, Decimal))), 'snapshot')


def _stamp(value, *, inventory=False):
    _require(isinstance(value, str) and len(value) <= 48 and 'T' in value and value.strip() == value, 'timestamp')
    stamp = datetime.fromisoformat(value)
    if inventory and stamp.tzinfo is None:
        # Inventory's actual outbox acknowledgement serializer uses naive UTC.
        stamp = stamp.replace(tzinfo=timezone.utc)
    _require(stamp.tzinfo is not None, 'timestamp')
    return stamp


def _acknowledged(event, now, day, *, inventory=False):
    _require(event is not None and event.status == 'synced', 'delivery')
    stamp = _stamp(event.synced_at, inventory=inventory)
    _require(stamp <= now and stamp.astimezone(ZONE).date() >= day, 'delivery_timestamp')


def _payload(event, aggregate, ident, kind, now, day):
    _acknowledged(event, now, day)
    _require((event.aggregate_type, event.aggregate_id, event.event_type, event.idempotency_key) ==
             (aggregate, _positive_id(ident), kind, f'{kind}:{ident}'), 'outbox_identity')
    payload = json.loads(event.payload_json, object_pairs_hook=_unique, parse_float=Decimal)
    _require(isinstance(payload, dict), 'outbox_payload')
    return payload


def _original_tender(order, payment, events, now, day):
    by_kind = {e.event_type: e for e in events[order.id]}
    final = _payload(by_kind.get('order.finalized'), 'order', order.id, 'order.finalized', now, day)
    _acknowledged(by_kind.get('inventory.sale_completed'), now, day, inventory=True)
    captured = final.get('payment_breakdown')
    _require(isinstance(captured, list) and len(captured) == 1, 'original_tender')
    _match(captured[0], payment, ('id', 'tender_type', 'amount_applied', 'amount_received',
                                  'change_given', 'reference_no', 'accounting_financial_account_id', 'is_cash'))


def _candidate(event, order, payment, source, movement, payout, direction, now, day):
    # A cash movement ID, original order ID, and refund payment ID are three
    # different receiver links. Never collapse them to an amount or a register.
    refund = payout is not None
    row = payout if refund else payment
    amount = row.amount if refund else row.amount_applied
    method = payment.tender_type
    account = _positive_id(payment.accounting_financial_account_id)
    if movement is not None:
        payload = _payload(event, 'cash_movement', movement.id, 'cash_movement.created', now, day)
        _match(payload, movement, ('id','cash_event_uuid','source_order_id','register_session_id',
                                    'register_id','event_date','direction','movement_type','category',
                                    'reference_no','accounting_financial_account_id','amount'))
        _require(payload.get('source_order_no') == order.order_no and
                 type(payload.get('integration_identity_version')) is int and
                 payload['integration_identity_version'] == 2 and
                 str(UUID(movement.cash_event_uuid)) == movement.cash_event_uuid, 'cash_event_identity')
        # The actual refund fallback is its unique receipt number. An ambiguous
        # cash refund with a reused sale reference is already held by triage.
        if refund:
            _require(movement.reference_no == source.refund_no and
                     movement.event_date == _stamp(utc_iso(source.created_at)).astimezone(ZONE).date().isoformat(),
                     'cash_refund_identity')
        external_id = 'cash-movement:' + movement.cash_event_uuid
        record_type, record_id = 'pos_cash_movement', movement.id
        reference, transaction_date = movement.reference_no, movement.event_date
        settlement_day = movement.event_date
    else:
        kind = 'payment.refunded' if refund else 'payment.collected'
        aggregate = 'refund_payment' if refund else 'order_payment'
        payload = _payload(event, aggregate, row.id, kind, now, day)
        _require(type(payload.get('order_id')) is int and payload['order_id'] == order.id
                 and payload.get('order_no') == order.order_no, 'original_order_link')
        captured = payload.get('payment')
        _match(captured, row, ('id','tender_type','reference_no','accounting_financial_account_id',
                               'amount' if refund else 'amount_applied'))
        reference = row.reference_no
        if refund:
            _match(payload, source, ('id','refund_uuid','refund_no','order_id','register_session_id',
                                     'register_id','refunded_amount'))
            _require(payload.get('created_at') == utc_iso(source.created_at), 'refund_timestamp')
            captured_lines = payload.get('lines')
            _require(isinstance(captured_lines, list) and len(captured_lines) == len(source.lines), 'refund_lines')
            lines = {line.id: line for line in source.lines}
            for line in captured_lines:
                _require(isinstance(line, dict) and type(line.get('id')) is int, 'refund_lines')
                original = lines.pop(line['id'], None)
                _require(original is not None, 'refund_lines')
                _match(line, original, ('id','order_line_id','item_name_snapshot','quantity',
                                        'unit_price','discount_amount','refunded_line_total'))
            external_id = f'refund-payment:{_positive_id(row.id)}'
            record_type, record_id = 'pos_refund_payment', row.id
            transaction_date = payload['created_at']
            settlement_day = _stamp(transaction_date).astimezone(ZONE).date().isoformat()
        else:
            _match(payload, order, ('id','order_uuid','business_date','register_session_id','register_id'))
            _match(captured, payment, ('amount_received','change_given'))
            external_id = _identity(reference)
            record_type, record_id = 'pos_order_payment', order.id
            transaction_date = settlement_day = order.business_date
    _require(day.isoformat() <= settlement_day <= now.astimezone(ZONE).date().isoformat(), 'settlement_date')
    return {'source_event_id': 'pos:cashflow_transaction:' + _identity(external_id),
            'external_id': external_id, 'linked_record_type': record_type,
            'linked_record_id': _positive_id(record_id), 'outbox_idempotency_key': event.idempotency_key,
            'pos_payment_id': _positive_id(row.id), 'refund_id': _positive_id(source.id) if refund else None,
            'financial_account_id': account, 'reference_no': _identity(reference),
            'payment_method': method, 'direction': direction, 'centavos': _cents(amount),
            'transaction_date': transaction_date, 'settlement_business_date': settlement_day}


def project_candidates(orders, day, revision, pin, started, bindings, movements, events, settlement_events):
    """All supported receipts must pass; a missing Chiller receipt is not zero."""
    try:
        check = _receipt_check(orders, day, bindings, movements, events,
                               allow_original_online_refund_ref=True)
        _require(not check['holds'], 'receipt_check')
        now = datetime.now(timezone.utc)
        _require(now.astimezone(ZONE).date() == day and timedelta(0) <= now - started <= timedelta(minutes=2),
                 'stale_read')
        indexed = {}
        for event in settlement_events:
            key = (event.aggregate_type, event.aggregate_id, event.event_type)
            _require(key not in indexed, 'duplicate_settlement_event')
            indexed[key] = event
        by_order = defaultdict(list)
        for movement in movements:
            by_order[movement.source_order_id].append(movement)
        receipts, seen = [], set()
        for order in orders:
            if order.status in ('draft', 'held', 'voided', 'merged', 'cancelled') and not (
                    order.payments or order.refunds or order.paid_amount or by_order[order.id]):
                continue
            category, net = next(iter(_order(order, bindings, events).items()))
            payment = order.payments[0]
            _original_tender(order, payment, events, now, day)
            candidates = []
            entries = [(order, None)] + [(refund, refund.payments[0]) for refund in order.refunds]
            for source, payout in entries:
                refund = payout is not None
                direction = 'out' if refund else 'in'
                row = payout if refund else payment
                if payment.is_cash:
                    fallback = source.refund_no if refund else order.order_no
                    kind = 'refund' if refund else 'cash_sale'
                    ref = row.reference_no or fallback
                    amount = row.amount if refund else row.amount_applied
                    matches = [move for move in by_order[order.id]
                               if (move.register_session_id, move.register_id, move.movement_type, move.direction,
                                   move.reference_no, move.accounting_financial_account_id, move.amount) ==
                                  (source.register_session_id, source.register_id, kind, direction, ref,
                                   payment.accounting_financial_account_id, amount)]
                    _require(len(matches) == 1, 'cash_movement')
                    movement = matches[0]
                    event = indexed.pop(('cash_movement', movement.id, 'cash_movement.created'), None)
                else:
                    movement = None
                    key = ('refund_payment', row.id, 'payment.refunded') if refund else ('order_payment', row.id, 'payment.collected')
                    event = indexed.pop(key, None)
                candidate = _candidate(event, order, payment, source, movement, payout, direction, now, day)
                _require(candidate['external_id'] not in seen, 'duplicate_accounting_identity')
                seen.add(candidate['external_id'])
                candidates.append(candidate)
            net_centavos = sum(row['centavos'] if row['direction'] == 'in' else -row['centavos'] for row in candidates)
            _require(net_centavos >= 0 and Decimal(net_centavos) == net * 100, 'settlement_total')
            if category == 'chiller':
                receipts.append({'order_id': _positive_id(order.id), 'order_uuid': _identity(order.order_uuid),
                                 'order_no': _identity(order.order_no), 'pos_net_centavos': net_centavos,
                                 'settlements': candidates})
        _require(not indexed, 'unexpected_settlement_event')
        observed = datetime.now(timezone.utc)
        _require(observed.astimezone(ZONE).date() == day and timedelta(0) <= observed - started <= timedelta(minutes=2),
                 'stale_read')
        if not receipts:
            return None
        return {'coverage': 'pos_chiller_settlement_candidates', 'sale_day': day.isoformat(),
                'observed_at': observed.isoformat(), 'mapping_revision': revision,
                'mapping_sha256': pin, 'receipts': receipts}
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError, OverflowError, IndexError, StopIteration):
        return None


def read_events(db, orders, movements):
    """Bounded exact source stream, including unexpected twins for an order."""
    scopes = (
        ('cash_movement', 'cash_movement.created', [m.id for m in movements]),
        ('order_payment', 'payment.collected', [p.id for order in orders for p in order.payments]),
        ('refund_payment', 'payment.refunded', [p.id for order in orders for r in order.refunds for p in r.payments]),
    )
    criteria = [and_(SyncOutboxEvent.aggregate_type == aggregate,
                     SyncOutboxEvent.event_type == kind,
                     SyncOutboxEvent.aggregate_id.in_(ids))
                for aggregate, kind, ids in scopes if ids]
    if not criteria:
        return []
    rows = db.scalars(select(SyncOutboxEvent).where(or_(*criteria)).limit(3001)).all()
    return rows if len(rows) <= 3000 else None
