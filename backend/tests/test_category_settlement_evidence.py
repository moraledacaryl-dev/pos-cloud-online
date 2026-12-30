"""Fictional SQLite POS workflow -> category settlement proof. No network."""
import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.api.chiller_source import chiller_candidates
from app.db.database import Base
from app.models.entities import CashMovement, CatalogItem, Outlet, Register, SyncOutboxEvent, User
from app.schemas.common import OrderCreate, OrderPaymentCreate, OrderPayPayload, RefundCreate, RefundLineCreate, RegisterSessionOpen
from app.services import category_sales_evidence as evidence
from app.services import category_settlement_evidence as settlement
from app.services.approval_guard import consume_protected_approval
from app.services.inventory_integration import _now_text, enqueue_inventory_event
from app.services.pos_service import create_order, create_refund, now_iso, open_register_session, pay_order

ZONE = ZoneInfo('Asia/Manila')


def bind(monkeypatch, day, *, first=None, last=None):
    mapping = json.dumps(dict(revision='fictional-chiller-v1',
        first_day=(first or day).isoformat(), last_day=(last or day).isoformat(), items=[
            dict(catalog_item_id=1, external_sku_id=101, external_menu_item_id=501,
                 item_name_snapshot='Fixture Chiller', prep_station='kitchen', category='chiller'),
            dict(catalog_item_id=2, external_sku_id=102, external_menu_item_id=502,
                 item_name_snapshot='Fixture Other', prep_station='kitchen', category='other'),
        ]))
    pin = sha256(mapping.encode()).hexdigest()
    monkeypatch.setenv('POS_CATEGORY_EVIDENCE_ENABLED', 'true')
    monkeypatch.setenv('POS_CATEGORY_MAP_JSON', mapping)
    monkeypatch.setenv('POS_CATEGORY_MAP_SHA256', pin)
    return pin


@pytest.fixture
def source(monkeypatch):
    engine = create_engine('sqlite:///:memory:', future=True)
    Base.metadata.create_all(bind=engine)
    day = datetime.now(ZONE).date()
    pin = bind(monkeypatch, day)
    with Session(engine) as db:
        outlet = Outlet(code='FIXTURE', name='Fictional Outlet', business_unit='F&B', is_active=True)
        owner = User(username='fixture-owner', hashed_password='unused-test-only', role='owner', is_active=True)
        db.add_all([outlet, owner])
        db.flush()
        register = Register(outlet_id=outlet.id, code='FIXTURE', name='Fictional Drawer',
                            accounting_financial_account_id=71, is_active=True)
        db.add_all([register,
            CatalogItem(id=1, external_sku_id=101, external_menu_item_id=501,
                        menu_item_name='Fixture Chiller', display_name='Fixture Chiller',
                        category_name='Test', prep_station='kitchen', price=25, is_active=True, is_available=True),
            CatalogItem(id=2, external_sku_id=102, external_menu_item_id=502,
                        menu_item_name='Fixture Other', display_name='Fixture Other',
                        category_name='Test', prep_station='kitchen', price=25, is_active=True, is_available=True)])
        db.commit()
        session = open_register_session(db, RegisterSessionOpen(register_id=register.id,
            business_date=day.isoformat(), shift_name='AM', opening_float=0))
        yield_data = dict(engine=engine, day=day, pin=pin, session_id=session['id'], owner_id=owner.id)
    yield yield_data
    engine.dispose()


def sale(source, *, tender='gcash', ref='FICT-ONLINE', refund_qty=None, mixed_category=False, split=False):
    with Session(source['engine']) as db:
        lines = ([{'catalog_item_id':1, 'quantity':1, 'unit_price':25},
                  {'catalog_item_id':2, 'quantity':1, 'unit_price':25}] if mixed_category
                 else [{'catalog_item_id':1, 'quantity':2, 'unit_price':25}])
        order = create_order(db, OrderCreate(register_session_id=source['session_id'], lines=lines))
        payments = [OrderPaymentCreate(tender_type=tender, amount_applied=25 if split else 50,
                     amount_received=25 if split else 50, reference_no=ref if tender=='gcash' else None,
                     accounting_financial_account_id=72 if tender=='gcash' else 71)]
        if split:
            payments.append(OrderPaymentCreate(tender_type='cash', amount_applied=25, amount_received=25))
        paid = pay_order(db, order['id'], OrderPayPayload(payments=payments))
        enqueue_inventory_event(db, paid, 'sale_completed')
        refund = None
        if refund_qty is not None:
            payload = RefundCreate(
                refund_mode='lines', reason_text='Fictional refund',
                lines=[RefundLineCreate(order_line_id=paid['lines'][0]['id'], quantity=refund_qty)])
            owner = db.get(User, source['owner_id'])
            with consume_protected_approval(
                db, requester=owner, payload=payload, approval_type='refund',
                entity_type='refund', entity_id=order['id'], requested_reason=payload.reason_text,
            ):
                refund = create_refund(db, order['id'], payload, cashier_user_id=owner.id, commit=False)
            db.commit()
        # This is an isolated fictional acknowledgement, not a posted financial
        # record or an actual Inventory/Accounting call.
        for row in db.query(SyncOutboxEvent).filter(SyncOutboxEvent.event_type.in_((
                'order.finalized','inventory.sale_completed','cash_movement.created',
                'payment.collected','payment.refunded'))):
            if row.status not in ('suppressed','blocked'):
                row.status = 'synced'
                row.synced_at = _now_text() if row.event_type.startswith('inventory.') else now_iso()
        db.commit()
        return paid, refund


def read(source, *, owner=False, day=None):
    statements = []
    def record(conn, cursor, statement, *args):
        statements.append(statement)
    engine = source['engine']
    event.listen(engine, 'before_cursor_execute', record)
    try:
        with Session(engine) as db:
            result = evidence.read_pos_day(db, day or source['day'], receipt_check=owner,
                                           settlement_candidates=not owner)
        assert all(s.strip().upper().startswith('SELECT') for s in statements)
        return result
    finally:
        event.remove(engine, 'before_cursor_execute', record)


def test_actual_cash_and_online_refunds_prove_distinct_identities(source):
    cash, cash_refund = sale(source, tender='cash', refund_qty=1)
    online, refund = sale(source, refund_qty=1)
    # The actual POS allocator retains the original provider reference for
    # online refunds. The owner count intentionally still flags it; only the
    # internal proof may distinguish the exact separate refund-payment event.
    owner = read(source, owner=True)
    assert owner['holds']['duplicate_reference'] == 1
    result = read(source)
    assert result['coverage'] == 'pos_chiller_settlement_candidates'
    assert result['sale_day'] == source['day'].isoformat()
    assert result['mapping_revision'] == 'fictional-chiller-v1'
    assert result['mapping_sha256'] == source['pin']
    assert 'verified_centavos' not in json.dumps(result)
    rows = {row['order_id']: row for row in result['receipts']}
    assert set(rows) == {cash['id'], online['id']}
    assert all(row['pos_net_centavos'] == 2500 for row in rows.values())
    with Session(source['engine']) as db:
        movements = {m.direction: m for m in db.query(CashMovement).filter_by(source_order_id=cash['id'])}
        for candidate in rows[cash['id']]['settlements']:
            movement = movements[candidate['direction']]
            assert candidate['external_id'] == 'cash-movement:' + movement.cash_event_uuid
            assert candidate['linked_record_type'] == 'pos_cash_movement'
            assert candidate['linked_record_id'] == movement.id
            assert candidate['source_event_id'] == 'pos:cashflow_transaction:' + candidate['external_id']
            assert candidate['refund_id'] == (cash_refund['id'] if movement.direction=='out' else None)
            assert candidate['transaction_date'] == source['day'].isoformat()
    collected, reversed_payment = rows[online['id']]['settlements']
    assert collected['linked_record_type'] == 'pos_order_payment'
    assert collected['linked_record_id'] == online['id']
    assert collected['pos_payment_id'] == online['payment_breakdown'][0]['id']
    assert collected['external_id'] == 'FICT-ONLINE' and collected['centavos'] == 5000
    assert reversed_payment['refund_id'] == refund['id']
    assert reversed_payment['linked_record_type'] == 'pos_refund_payment'
    refund_payment = refund['payments'][0]['id']
    assert reversed_payment['linked_record_id'] == refund_payment
    assert reversed_payment['external_id'] == f'refund-payment:{refund_payment}'
    assert reversed_payment['source_event_id'] == f'pos:cashflow_transaction:refund-payment:{refund_payment}'
    assert reversed_payment['direction'] == 'out' and reversed_payment['centavos'] == 2500
    assert reversed_payment['reference_no'] == collected['reference_no']
    assert reversed_payment['transaction_date'] == refund['created_at']


def test_actual_full_refund_has_provisional_net_zero_not_a_missing_sale(source):
    paid, refund = sale(source, refund_qty=2)
    result = read(source)
    assert result['receipts'][0]['order_id'] == paid['id']
    assert result['receipts'][0]['pos_net_centavos'] == 0
    assert result['receipts'][0]['settlements'][1]['refund_id'] == refund['id']


@pytest.mark.parametrize('case', ['missing_order_id','wrong_order_id','wrong_account','wrong_amount',
                                  'pending','future_ack','duplicate_event','legacy_cash','bad_cash_uuid',
                                  'changed_refund_link','duplicate_json','physical_return'])
def test_unproven_settlement_holds_entire_candidate_source(source, case):
    cash = case in ('legacy_cash', 'bad_cash_uuid')
    paid, refund = sale(source, tender='cash' if cash else 'gcash',
                        refund_qty=1 if case in ('changed_refund_link','physical_return') else None)
    with Session(source['engine']) as db:
        kind = 'cash_movement.created' if cash else ('payment.refunded' if case=='changed_refund_link' else 'payment.collected')
        row = db.query(SyncOutboxEvent).filter_by(event_type=kind).one()
        original = json.loads(row.payload_json)
        if case == 'missing_order_id': original.pop('order_id')
        elif case == 'wrong_order_id': original['order_id'] += 100
        elif case == 'wrong_account': original['payment']['accounting_financial_account_id'] += 100
        elif case == 'wrong_amount': original['payment']['amount_applied'] -= 1
        elif case == 'pending': row.status = 'pending'
        elif case == 'future_ack': row.synced_at = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        elif case == 'legacy_cash': original['integration_identity_version'] = 1
        elif case == 'bad_cash_uuid': original['cash_event_uuid'] = str(uuid4())
        elif case == 'changed_refund_link': original['refund_uuid'] = str(uuid4())
        elif case == 'duplicate_event':
            db.add(SyncOutboxEvent(event_uuid=str(uuid4()), aggregate_type=row.aggregate_type,
                aggregate_id=row.aggregate_id, event_type=row.event_type, idempotency_key=row.idempotency_key+':twin',
                payload_json=row.payload_json, status=row.status, synced_at=row.synced_at))
        elif case == 'physical_return':
            enqueue_inventory_event(db, paid, 'sale_returned', return_id=str(refund['id']),
                                    return_lines=[{'external_product_id':'101','quantity':1,
                                                   'inventory_disposition':'restore_stock'}], commit=False)
        row.payload_json = json.dumps(original)
        if case == 'duplicate_json':
            row.payload_json = row.payload_json.replace('"order_id":', '"order_id": 9999, "order_id":', 1)
        db.commit()
    assert read(source) is None


@pytest.mark.parametrize('case',['mixed_tender','mixed_category','duplicate_reference','no_data','stale_day','stale_mapping','stale_read','disabled'])
def test_incomplete_stale_or_ambiguous_sources_do_not_return_candidates(source, monkeypatch, case):
    if case == 'mixed_tender': sale(source, split=True)
    elif case == 'mixed_category': sale(source, mixed_category=True)
    elif case == 'duplicate_reference':
        sale(source)
        sale(source)  # distinct orders, same exact provider reference
    elif case == 'no_data': pass
    else:
        sale(source)
        if case == 'stale_day':
            assert read(source, day=source['day']-timedelta(days=1)) is None
            return
        elif case == 'stale_mapping':
            yesterday = source['day'] - timedelta(days=1)
            bind(monkeypatch, source['day'], first=yesterday, last=yesterday)
        elif case == 'stale_read':
            class Future(datetime):
                @classmethod
                def now(cls, tz=None):
                    return datetime.now(tz) + timedelta(minutes=3)
            monkeypatch.setattr(settlement, 'datetime', Future)
        elif case == 'disabled':
            monkeypatch.delenv('POS_CATEGORY_EVIDENCE_ENABLED')
    assert read(source) is None


KEY = 'Fict-Source-9L2uNq5zJ8vT1sD7wC0bR3xA'


def chiller_request(*, key=KEY, peer='127.0.0.1', forwarded=False, query=b'', duplicate=False):
    headers = [(b'x-pos-chiller-manifest-key', key.encode())] if key else []
    if duplicate:
        headers *= 2
    if forwarded:
        headers.append((b'x-forwarded-for', b'127.0.0.1'))
    return Request({'type': 'http', 'method': 'GET', 'scheme': 'http',
                    'path': '/api/integrations/accounting/chiller-settlement-candidates',
                    'query_string': query, 'headers': headers,
                    'client': (peer, 1234), 'server': ('127.0.0.1', 8100)})


def bind_private_chiller(monkeypatch):
    monkeypatch.setenv('POS_CHILLER_SOURCE_ENABLED', 'true')
    monkeypatch.setenv('POS_CHILLER_SOURCE_PROPERTY_ID', '253718')
    monkeypatch.setenv('POS_CHILLER_SOURCE_MAPPING_REVISION', 'fictional-chiller-v1')
    monkeypatch.setenv('POS_CHILLER_MANIFEST_KEY', KEY)


def test_private_chiller_handoff_real_pos_snapshot(source, monkeypatch):
    bind_private_chiller(monkeypatch)
    with Session(source['engine']) as db:
        assert chiller_candidates(chiller_request(), db).status_code == 503
    sale(source, tender='cash', refund_qty=1)
    sale(source, refund_qty=1)
    with Session(source['engine']) as db:
        response = chiller_candidates(chiller_request(), db)
        assert response.status_code == 200
        assert response.headers['cache-control'] == 'private, no-store'
        result = json.loads(response.body)
        assert result['property_id'] == '253718'
        assert len(result['candidates']['receipts']) == 2
        assert all(r['pos_net_centavos'] == 2500 for r in result['candidates']['receipts'])
    monkeypatch.setenv('POS_CHILLER_SOURCE_MAPPING_REVISION', 'different')
    with Session(source['engine']) as db:
        assert chiller_candidates(chiller_request(), db).status_code == 503


def test_chiller_handoff_refuses_public_forwarded_wrong_or_aliased_key(source, monkeypatch):
    bind_private_chiller(monkeypatch)
    for req, code in [(chiller_request(peer='192.0.2.1'), 404), (chiller_request(forwarded=True), 404),
                      (chiller_request(query=b'day=2026-01-01'), 404), (chiller_request(key='wrong'), 401),
                      (chiller_request(key=None), 401), (chiller_request(duplicate=True), 401)]:
        with Session(source['engine']) as db:
            response = chiller_candidates(req, db)
            assert response.status_code == code
            assert response.headers['cache-control'] == 'private, no-store'
            assert 'receipts' not in json.loads(response.body)
    monkeypatch.setenv('POS_RECEPTION_SUMMARY_KEY', KEY)
    with Session(source['engine']) as db:
        assert chiller_candidates(chiller_request(), db).status_code == 503
    monkeypatch.setenv('POS_CHILLER_SOURCE_ENABLED', 'false')
    with Session(source['engine']) as db:
        assert chiller_candidates(chiller_request(), db).status_code == 404
