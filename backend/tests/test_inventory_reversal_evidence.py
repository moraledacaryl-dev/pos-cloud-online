"""Actual fictional POS checkout/protected void/refund -> Inventory wire evidence."""
import asyncio
import json
from hashlib import sha256
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session
from test_category_settlement_evidence import source as _source

from app.api import orders
from app.models.entities import AuditLog, CatalogItem, ManagerApproval, SyncOutboxEvent, User
from app.schemas.common import OrderCreate, OrderPaymentCreate, OrderPayPayload, OrderVoidPayload, RefundCreate, RefundLineCreate
from app.services import inventory_integration as integration
from app.services.pos_service import create_order, pay_order

source = _source


def checkout(source):
    with Session(source['engine']) as db:
        order = create_order(db, OrderCreate(register_session_id=source['session_id'],
                        lines=[{'catalog_item_id': 1, 'quantity': 3, 'unit_price': 25}]))
        paid = pay_order(db, order['id'], OrderPayPayload(payments=[
            OrderPaymentCreate(tender_type='gcash', amount_applied=75, amount_received=75,
                               reference_no='FICT-I04-PAYMENT', accounting_financial_account_id=72)]))
        row = integration.enqueue_inventory_event(db, paid, 'sale_completed')
        return paid, row.id


def transport(monkeypatch):
    calls = []
    mode = {'ack': 'exact'}
    remote_sale_id, remote_stock_id = str(uuid4()), str(uuid4())

    class Response:
        status_code = 201
        text = ''
        def __init__(self, body):
            self.body = body
        def json(self):
            return self.body

    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_args):
            return None
        async def post(self, url, json):
            calls.append(json)
            event = json['event_type']
            body = {k: json[k] for k in ('external_event_id', 'external_sale_id', 'pos_system', 'event_type')}
            body.update(status='processed', id=remote_sale_id if event == 'sale_completed' else str(uuid4()),
                        stock_document_id=remote_stock_id if event == 'sale_completed' else None,
                        reversal_of_event_id=None if event == 'sale_completed' else remote_sale_id, error=None)
            if mode['ack'] == 'generic':
                return Response({'ok': True})
            if mode['ack'] == 'wrong_reference':
                body['external_sale_id'] = 'wrong-original'
            elif mode['ack'] == 'wrong_stock':
                body['stock_document_id'] = remote_stock_id
            return Response(body)

    monkeypatch.setattr(integration.settings, 'inventory_integration_enabled', True)
    monkeypatch.setattr(integration.settings, 'inventory_api_base', 'https://fictional-inventory.invalid/api')
    monkeypatch.setattr(integration.settings, 'inventory_integration_token', 'fictional-test-only')
    monkeypatch.setattr(integration.httpx, 'AsyncClient', Client)
    monkeypatch.setattr(orders, 'publish_refund_kds_refresh', lambda *a, **kw: None)
    monkeypatch.setattr(orders, 'publish_void_kds_refresh', lambda *a, **kw: None)
    return calls, mode


def deliver(source, event):
    with Session(source['engine']) as db:
        return asyncio.run(integration.run_inventory_outbox_sync(db, event_id=event))


def explicit_refund(source, paid, *, disposition='waste', qty=1, owner=True):
    with Session(source['engine']) as db:
        user = db.get(User, source['owner_id'])
        if not owner:
            user = User(username='fictional-unapproved-cashier', hashed_password='test-only', role='cashier', is_active=True)
            db.add(user)
            db.commit()
        result = orders.refund_order(paid['id'], RefundCreate(
            refund_mode='lines', reason_text='Fictional return',
            lines=[RefundLineCreate(order_line_id=paid['lines'][0]['id'], quantity=qty,
                                    inventory_disposition=disposition)]), db=db, current_user=user)
        return result


def by_kind(source, kind):
    with Session(source['engine']) as db:
        return db.query(SyncOutboxEvent).filter_by(event_type=kind).one_or_none()


def test_real_protected_waste_return_uses_original_sku_and_exact_inventory_response(source, monkeypatch):
    calls, mode = transport(monkeypatch)
    paid, sale_id = checkout(source)
    assert deliver(source, sale_id)['synced'] == 1
    original_sku = calls[0]['lines'][0]['external_product_id']
    with Session(source['engine']) as db:
        db.get(CatalogItem, 1).sku_code = 'CHANGED-CATALOG-SKU'
        db.commit()
    refund = explicit_refund(source, paid)
    event = by_kind(source, 'inventory.sale_returned')
    assert event and json.loads(event.payload_json)['lines'] == [
        {'external_product_id': original_sku, 'quantity': 1.0, 'inventory_disposition': 'waste'}]
    assert json.loads(event.payload_json)['external_event_id'] == f"pos:{paid['order_uuid']}:sale_returned:{refund['id']}"
    mode['ack'] = 'wrong_stock'
    assert deliver(source, event.id)['retrying'] == 1
    with Session(source['engine']) as db:
        row = db.get(SyncOutboxEvent, event.id)
        row.next_retry_at = None
        before = row.payload_json
        db.commit()
    mode['ack'] = 'exact'
    assert deliver(source, event.id)['synced'] == 1
    assert calls[1] == calls[2]  # retry is immutable
    assert by_kind(source, 'inventory.sale_returned').payload_json == before
    assert by_kind(source, 'inventory.sale_refunded') is None


def test_financial_refund_does_not_return_stock_and_unapproved_disposition_is_denied(source, monkeypatch):
    calls, _ = transport(monkeypatch)
    paid, sale_id = checkout(source)
    assert deliver(source, sale_id)['synced'] == 1
    with pytest.raises(HTTPException) as denied:
        explicit_refund(source, paid, owner=False)
    assert denied.value.status_code == 400
    with pytest.raises(HTTPException) as restore:
        explicit_refund(source, paid, disposition='restore_stock')
    assert restore.value.status_code == 400
    explicit_refund(source, paid, disposition='no_stock_change')
    assert by_kind(source, 'inventory.sale_returned') is None
    assert by_kind(source, 'inventory.sale_refunded') is None
    assert len(calls) == 1


def test_real_protected_void_uses_immutable_sale_snapshot_and_exact_response(source, monkeypatch):
    calls, _ = transport(monkeypatch)
    paid, sale_id = checkout(source)
    assert deliver(source, sale_id)['synced'] == 1
    with Session(source['engine']) as db:
        db.get(CatalogItem, 1).sku_code = 'CHANGED-CATALOG-SKU'
        db.commit()
        owner = db.get(User, source['owner_id'])
        orders.cancel_order(paid['id'], OrderVoidPayload(reason='Fictional void'), db=db, current_user=owner)
    reversal = by_kind(source, 'inventory.sale_voided')
    assert reversal
    assert deliver(source, reversal.id)['synced'] == 1
    assert calls[1]['lines'] == calls[0]['lines']


@pytest.mark.parametrize('case', ['missing_original', 'original_link', 'finalized_mapping', 'return_id',
                                 'missing_audit', 'approval_digest', 'changed_return_quantity', 'financial_only'])
def test_canonical_return_without_exact_original_and_disposition_stays_held(source, monkeypatch, case):
    calls, _ = transport(monkeypatch)
    paid, sale_id = checkout(source)
    assert deliver(source, sale_id)['synced'] == 1
    refund = explicit_refund(source, paid, disposition='no_stock_change' if case == 'financial_only' else 'waste')
    if case == 'financial_only':
        with Session(source['engine']) as db:
            integration.enqueue_inventory_event(db, paid, 'sale_returned', return_id=str(refund['id']),
                return_lines=[{'external_product_id': calls[0]['lines'][0]['external_product_id'], 'quantity': 1,
                               'inventory_disposition': 'waste'}])
    event = by_kind(source, 'inventory.sale_returned')
    with Session(source['engine']) as db:
        if case == 'missing_original':
            db.delete(db.get(SyncOutboxEvent, sale_id))
        elif case == 'original_link':
            row = db.get(SyncOutboxEvent, sale_id)
            value = json.loads(row.payload_json)
            value['external_sale_id'] = str(uuid4())
            row.payload_json = json.dumps(value)
        elif case == 'finalized_mapping':
            row = db.query(SyncOutboxEvent).filter_by(event_type='order.finalized').one()
            value = json.loads(row.payload_json)
            value['lines'][0]['sku_code'] = 'CHANGED-SNAPSHOT'
            row.payload_json = json.dumps(value)
        elif case == 'return_id':
            row = db.get(SyncOutboxEvent, event.id)
            value = json.loads(row.payload_json)
            value['external_event_id'] += '9'
            row.idempotency_key = 'inventory:' + value['external_event_id']
            row.payload_json = json.dumps(value)
        elif case == 'missing_audit':
            db.delete(db.query(AuditLog).filter_by(action='refund.created').one())
        elif case == 'approval_digest':
            grant = db.query(ManagerApproval).filter_by(approval_type='refund').one()
            value = json.loads(grant.request_details_json)
            value['protected_payload']['lines'][0]['inventory_disposition'] = 'no_stock_change'
            grant.request_details_json = json.dumps(value)
        elif case == 'changed_return_quantity':
            row = db.get(SyncOutboxEvent, event.id)
            value = json.loads(row.payload_json)
            value['lines'][0]['quantity'] = 2
            row.payload_json = json.dumps(value)
        db.commit()
    result = deliver(source, event.id)
    assert result['blocked'] == 1
    assert by_kind(source, 'inventory.sale_returned').status == 'blocked'
    assert len(calls) == 1


def test_canonical_generic_success_does_not_acknowledge_sale_and_exact_retry_can_recover(source, monkeypatch):
    calls, mode = transport(monkeypatch)
    paid, sale_id = checkout(source)
    mode['ack'] = 'generic'
    assert deliver(source, sale_id)['retrying'] == 1
    with Session(source['engine']) as db:
        row = db.get(SyncOutboxEvent, sale_id)
        assert row.synced_at is None and row.status == 'inventory_retry'
        row.next_retry_at = None
        db.commit()
    mode['ack'] = 'wrong_reference'
    assert deliver(source, sale_id)['retrying'] == 1
    with Session(source['engine']) as db:
        row = db.get(SyncOutboxEvent, sale_id)
        row.next_retry_at = None
        db.commit()
    mode['ack'] = 'exact'
    assert deliver(source, sale_id)['synced'] == 1
    assert calls[0] == calls[1] == calls[2]

def configured_mapping(monkeypatch, *, option_id=8, state='approved', key='fixture-extra', pin=True, duplicate=False):
    row = {'catalog_item_id': 1, 'external_product_id': '101',
           'pos_choices': [{'group_id': 7, 'option_id': option_id}],
           'inventory_modifier_keys': [key], 'state': state,
           'review_reference': 'fictional-review-1'}
    raw = json.dumps({'revision': 'fixture-v1', 'rows': [row, row] if duplicate else [row]})
    monkeypatch.setattr(integration.settings, 'inventory_modifier_mapping_enabled', True)
    monkeypatch.setattr(integration.settings, 'inventory_modifier_mapping_json', raw)
    monkeypatch.setattr(integration.settings, 'inventory_modifier_mapping_sha256', sha256(raw.encode()).hexdigest() if pin else '')


def checkout_with_modifier(source, *, choice=8, empty=False, omitted=False):
    with Session(source['engine']) as db:
        item = db.get(CatalogItem, 1)
        item.modifier_groups_json = json.dumps([{'id': 7, 'mode': 'single',
            'options': [{'id': choice, 'label': 'Fixture Extra', 'price_delta': '5'}]}])
        db.commit()
        line = {'catalog_item_id': 1, 'quantity': 3}
        if not omitted:
            line['modifiers'] = [] if empty else [{'id': '7', 'labels': ['Fixture Extra']}]
        order = create_order(db, OrderCreate(register_session_id=source['session_id'], lines=[line]))
        total = 75 if empty or omitted else 90
        paid = pay_order(db, order['id'], OrderPayPayload(payments=[
            OrderPaymentCreate(tender_type='gcash', amount_applied=total, amount_received=total,
                               reference_no='FICT-MODIFIER-PAYMENT', accounting_financial_account_id=72)]))
        row = integration.enqueue_inventory_event(db, paid, 'sale_completed')
        return paid, row.id


@pytest.mark.parametrize('case', ['disabled', 'wrong_type', 'pending', 'revoked', 'duplicate', 'unpinned', 'label_only'])
def test_reviewed_mapping_holds_unknown_or_unapproved_selection(source, monkeypatch, case):
    calls, _ = transport(monkeypatch)
    configured_mapping(monkeypatch, option_id='8' if case == 'wrong_type' else 8,
                       state=case if case in ('pending', 'revoked') else 'approved',
                       duplicate=case == 'duplicate', pin=case != 'unpinned')
    if case == 'disabled':
        monkeypatch.setattr(integration.settings, 'inventory_modifier_mapping_enabled', False)
    paid, sale_id = checkout_with_modifier(source, choice=None if case == 'label_only' else 8)
    assert paid['status'] == 'paid'
    assert deliver(source, sale_id)['blocked'] == 1
    assert calls == []


@pytest.mark.parametrize('kind', ['void', 'return'])
def test_reviewed_modifier_sale_retry_and_reversal_keep_original_vector(source, monkeypatch, kind):
    calls, mode = transport(monkeypatch)
    configured_mapping(monkeypatch)
    paid, sale_id = checkout_with_modifier(source)
    assert paid['status'] == 'paid'
    sale = by_kind(source, 'inventory.sale_completed')
    body = json.loads(sale.payload_json)
    assert body['lines'] == [{'external_product_id': '101', 'quantity': 3.0,
                              'inventory_modifier_keys': ['fixture-extra']}]
    assert body['_modifier_mapping_evidence'][0]['review_reference'] == 'fictional-review-1'
    mode['ack'] = 'generic'
    assert deliver(source, sale_id)['retrying'] == 1
    with Session(source['engine']) as db:
        db.get(CatalogItem, 1).sku_code = 'REPLACEMENT'
        db.get(SyncOutboxEvent, sale_id).next_retry_at = None
        db.commit()
    configured_mapping(monkeypatch, key='new-fixture-key')
    mode['ack'] = 'exact'
    assert deliver(source, sale_id)['synced'] == 1
    assert calls[0] == calls[1]
    assert '_modifier_mapping_evidence' not in calls[0]
    assert by_kind(source, 'inventory.sale_completed').payload_json == sale.payload_json
    if kind == 'void':
        with Session(source['engine']) as db:
            owner = db.get(User, source['owner_id'])
            orders.cancel_order(paid['id'], OrderVoidPayload(reason='Fictional modifier void'),
                                db=db, current_user=owner)
        event = by_kind(source, 'inventory.sale_voided')
        expected = calls[0]['lines']
    else:
        explicit_refund(source, paid)
        event = by_kind(source, 'inventory.sale_returned')
        expected = [{'external_product_id': '101', 'quantity': 1.0,
                     'inventory_modifier_keys': ['fixture-extra'], 'inventory_disposition': 'waste'}]
    assert deliver(source, event.id)['synced'] == 1
    assert calls[-1]['lines'] == expected


@pytest.mark.parametrize('missing', [False, True])
def test_known_empty_selection_is_not_legacy_unknown(source, monkeypatch, missing):
    calls, _ = transport(monkeypatch)
    configured_mapping(monkeypatch)
    _, sale_id = checkout_with_modifier(source, empty=not missing, omitted=missing)
    assert deliver(source, sale_id)['synced'] == 1
    assert ('inventory_modifier_keys' not in calls[0]['lines'][0]) == missing
    if not missing:
        assert calls[0]['lines'][0]['inventory_modifier_keys'] == []


@pytest.mark.parametrize('tampering', ['keys', 'missing_proof', 'both_removed'])
def test_tampered_mapping_snapshot_blocks_delivery(source, monkeypatch, tampering):
    calls, _ = transport(monkeypatch)
    configured_mapping(monkeypatch)
    _, sale_id = checkout_with_modifier(source)
    with Session(source['engine']) as db:
        row = db.get(SyncOutboxEvent, sale_id)
        body = json.loads(row.payload_json)
        if tampering == 'keys':
            body['lines'][0]['inventory_modifier_keys'] = ['different-key']
        else:
            body.pop('_modifier_mapping_evidence')
            if tampering == 'both_removed':
                body['lines'][0].pop('inventory_modifier_keys')
        row.payload_json = json.dumps(body)
        db.commit()
    assert deliver(source, sale_id)['blocked'] == 1
    assert calls == []
