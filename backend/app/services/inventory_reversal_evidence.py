"""Prove canonical POS stock-neutral lifecycle handoffs from retained source facts.

Legacy accepted events are not rewritten. New canonical order UUIDs must have
an exact original sale snapshot and actual approved refund/void evidence before
an event can be sent to Inventory. This does not grant or restore any stock.
"""
import json
import re
from decimal import Decimal
from uuid import UUID

from app.models.entities import AuditLog, ManagerApproval, PosOrder, Refund, SyncOutboxEvent
from app.services import inventory_modifier_mapping
from app.services.approval_service import protected_payload_digest

MAX_LINES = 1000


def canonical_uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except (TypeError, ValueError, AttributeError):
        return False


def require(value):
    if not value:
        raise ValueError('Original POS Inventory lifecycle evidence requires review.')


def _pairs(values):
    obj = dict(values)
    require(len(obj) == len(values))
    return obj


def _json(value):
    result = json.loads(value or '{}', object_pairs_hook=_pairs)
    require(isinstance(result, dict))
    return result


def _quantity(value):
    require(type(value) in (int, float, str, Decimal))
    amount = Decimal(str(value))
    require(amount.is_finite() and 0 < amount <= 100000000
            and amount.quantize(Decimal('0.0001')) == amount)
    return amount


def _one(query):
    rows = query.limit(2).all()
    require(len(rows) == 1)
    return rows[0]


def _event(db, order_id, kind):
    return _one(db.query(SyncOutboxEvent).filter_by(
        aggregate_type='order', aggregate_id=order_id, event_type=kind))


def _line_key(row):
    product = str(row.get('external_product_id') or row.get('sku_code') or row.get('external_sku_id') or '').strip()
    require(product and len(product) <= 150)
    return product, _quantity(row.get('quantity'))


def original_sale(db, order_id, order_uuid, *, synced):
    """Bind original Inventory lines to the exact ordered finalized POS line IDs."""
    order = db.get(PosOrder, order_id)
    require(order and order.order_uuid == order_uuid and canonical_uuid(order_uuid))
    original = _event(db, order_id, 'inventory.sale_completed')
    sale = _json(original.payload_json)
    expected = f'pos:{order_uuid}:sale_completed'
    require(original.idempotency_key == f'inventory:{expected}'
            and sale.get('external_event_id') == expected and sale.get('external_sale_id') == order_uuid
            and sale.get('event_type') == 'sale_completed' and sale.get('pos_system') == 'hidden-oasis-pos'
            and sale.get('_order_no') == order.order_no and sale.get('_unmapped_lines') == []
            and isinstance(sale.get('lines'), list) and 0 < len(sale['lines']) <= MAX_LINES
            and (not synced or original.status == 'synced' and original.synced_at))
    finalized = _event(db, order_id, 'order.finalized')
    captured = _json(finalized.payload_json)
    require(finalized.idempotency_key == f'order.finalized:{order_id}'
            and captured.get('id') == order_id and captured.get('order_uuid') == order_uuid
            and captured.get('order_no') == order.order_no and captured.get('status') in ('paid', 'folio_pending')
            and isinstance(captured.get('lines'), list) and len(captured['lines']) == len(sale['lines']))
    proofs = sale.get('_modifier_mapping_evidence', [])
    require(isinstance(proofs, list) and all(isinstance(p, dict) and type(p.get('line_id')) is int for p in proofs))
    by_line = {p['line_id']: p for p in proofs}
    require(len(by_line) == len(proofs))
    mapped = {}
    for final_line, inventory_line in zip(captured['lines'], sale['lines']):
        require(isinstance(final_line, dict) and isinstance(inventory_line, dict)
                and type(final_line.get('id')) is int and final_line['id'] > 0 and final_line['id'] not in mapped
                and _line_key(final_line) == _line_key(inventory_line)
                and set(inventory_line) in ({'external_product_id', 'quantity'},
                    {'external_product_id', 'quantity', 'inventory_modifier_keys'}))
        if 'inventory_modifier_keys' in inventory_line:
            keys = inventory_modifier_mapping.inventory_keys(inventory_line['inventory_modifier_keys'])
            if keys:
                inventory_modifier_mapping.verify_snapshot(
                    final_line, _line_key(inventory_line)[0], keys, by_line.pop(final_line['id'], None))
            else:
                require(final_line.get('modifier_evidence') == [])
        else:
            require(not final_line.get('modifier_evidence'))
        mapped[final_line['id']] = inventory_line
    require(not by_line)
    return order, original, sale, mapped


def _approval(db, *, action, entity_type, entity_id, order_id, requester, approver=None):
    audit = _one(db.query(AuditLog).filter_by(action=action, entity_type=entity_type, entity_id=str(entity_id)))
    details = _json(audit.details_json)
    require(details.get('order_id') == order_id and audit.actor_user_id == requester
            and type(details.get('approval_id')) is int and details['approval_id'] > 0)
    grant = db.get(ManagerApproval, details['approval_id'])
    kind = 'refund' if action == 'refund.created' else 'void'
    require(grant and grant.status == 'consumed' and grant.approval_type == kind
            and grant.entity_type == entity_type and grant.entity_id == str(order_id)
            and grant.requested_by_user_id == requester and grant.approved_by_user_id
            and (approver is None or grant.approved_by_user_id == approver))
    data = _json(grant.request_details_json)
    protected, meta = data.get('protected_payload'), data.get('_approval_grant')
    require(isinstance(protected, dict) and isinstance(meta, dict) and meta.get('consumed_at')
            and meta.get('payload_digest') == protected_payload_digest(protected))
    return protected, details


def proved_return_lines(db, order_id, order_uuid, return_id, *, synced=False):
    """Derive explicit approved waste lines from immutable original sale and grant.

    The live catalog SKU is never substituted for the originally sold SKU.
    """
    order, original, sale, mapped = original_sale(db, order_id, order_uuid, synced=synced)
    require(isinstance(return_id, str) and re.fullmatch(r'[1-9][0-9]{0,18}', return_id))
    refund = db.get(Refund, int(return_id))
    require(refund and refund.order_id == order.id and refund.refund_mode == 'lines'
            and refund.cashier_user_id and refund.approved_by_user_id)
    protected, details = _approval(db, action='refund.created', entity_type='refund', entity_id=refund.id,
                                   order_id=order.id, requester=refund.cashier_user_id,
                                   approver=refund.approved_by_user_id)
    require(details.get('refund_id') == refund.id and protected.get('refund_mode') == 'lines'
            and isinstance(protected.get('lines'), list) and 0 < len(protected['lines']) <= MAX_LINES)
    actual = {}
    for line in refund.lines:
        require(line.order_line_id in mapped and line.order_line_id not in actual)
        actual[line.order_line_id] = _quantity(line.quantity)
    requested, result = {}, []
    for line in protected['lines']:
        require(isinstance(line, dict) and type(line.get('order_line_id')) is int)
        ident = line['order_line_id']
        qty, disposition = _quantity(line.get('quantity')), line.get('inventory_disposition') or 'no_stock_change'
        require(ident in mapped and ident in actual and ident not in requested and actual[ident] == qty
                and qty <= _line_key(mapped[ident])[1] and disposition in ('no_stock_change', 'waste'))
        requested[ident] = qty
        if disposition == 'waste':
            result.append({'external_product_id': _line_key(mapped[ident])[0],
                           'quantity': float(qty), 'inventory_disposition': 'waste',
                           **({'inventory_modifier_keys': mapped[ident]['inventory_modifier_keys']}
                              if 'inventory_modifier_keys' in mapped[ident] else {})})
    require(actual == requested and result)
    return result


def _vector(lines):
    require(isinstance(lines, list) and 0 < len(lines) <= MAX_LINES)
    require(all(isinstance(row, dict) and set(row) - {'inventory_disposition', 'inventory_modifier_keys'}
                == {'external_product_id', 'quantity'} for row in lines))
    return [(_line_key(row), row.get('inventory_disposition'),
             tuple(inventory_modifier_mapping.inventory_keys(row['inventory_modifier_keys']))
             if 'inventory_modifier_keys' in row else None) for row in lines]


def check_reversal(db, row, payload):
    """Before delivery, prove actual source and matching immutable outbox."""
    order_id, uuid = row.aggregate_id, payload['external_sale_id']
    event = payload['event_type']
    order, original, sale, _ = original_sale(db, order_id, uuid, synced=True)
    require(row.aggregate_type == 'order' and row.event_type == f'inventory.{event}'
            and original.id < row.id and payload.get('pos_system') == 'hidden-oasis-pos'
            and payload.get('_order_no') == order.order_no and payload.get('_unmapped_lines') == []
            and row.idempotency_key == f"inventory:{payload['external_event_id']}")
    prefix = f'pos:{uuid}:{event}'
    if event == 'sale_returned':
        require(payload['external_event_id'].startswith(prefix + ':'))
        proved = proved_return_lines(db, order_id, uuid, payload['external_event_id'][len(prefix) + 1:], synced=True)
        require(_vector(proved) == _vector(payload['lines']))
    elif event == 'sale_voided':
        require(payload['external_event_id'] == prefix and order.status == 'voided'
                and _vector(payload['lines']) == _vector(sale['lines']))
        void = _event(db, order_id, 'order.voided')
        body = _json(void.payload_json)
        require(body.get('id') == order_id and body.get('order_uuid') == uuid and body.get('status') == 'voided')
        audit = _one(db.query(AuditLog).filter_by(action='order.voided', entity_type='order', entity_id=str(order_id)))
        protected, details = _approval(db, action='order.voided', entity_type='order', entity_id=order_id,
                                       order_id=order_id, requester=audit.actor_user_id)
        require(protected.get('reason') and protected['reason'] == details.get('reason') == body.get('reason'))
    else:
        # Historical financial-only refund events are retained but not a
        # confirmed physical return. Sender no longer creates these; only
        # an exact original full vector can pass the neutral legacy lane.
        require(event == 'sale_refunded' and payload['external_event_id'] == prefix
                and _vector(payload['lines']) == _vector(sale['lines']))


def valid_ack(response, payload):
    """A generic 2xx/HTML is not proof of the dedicated Inventory event."""
    try:
        result = response.json()
        event = payload['event_type']
        require(isinstance(result, dict) and result.get('status') == 'processed'
                and all(result.get(key) == payload[key] for key in (
                    'external_event_id', 'external_sale_id', 'pos_system', 'event_type'))
                and canonical_uuid(result.get('id')) and result.get('error') is None)
        if event == 'sale_completed':
            require(canonical_uuid(result.get('stock_document_id')) and result.get('reversal_of_event_id') is None)
        else:
            require(result.get('stock_document_id') is None and canonical_uuid(result.get('reversal_of_event_id')))
        return True
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
        return False
