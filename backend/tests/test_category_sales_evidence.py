"""Synthetic snapshots only. No POS financial writes."""
import json
from datetime import date
from decimal import Decimal as D
from hashlib import sha256
from types import SimpleNamespace as Row

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.db.database import Base
from app.services import category_sales_evidence as evidence

DAY = date(2026, 12, 28)
ITEMS = [dict(catalog_item_id=i, external_sku_id=i+10, external_menu_item_id=None,
              item_name_snapshot='Fixture '+str(i), prep_station='Test', category=key)
         for i, key in enumerate(['chiller', 'ice_cream', 'other'], 1)]


def mapping(items=ITEMS):
    return json.dumps(dict(revision='fixture-1', first_day=DAY.isoformat(), last_day=DAY.isoformat(), items=items))


def pin(raw):
    return sha256(raw.encode()).hexdigest()


def example():
    lines = [Row(**item, id=i, unit_price=D('25'), quantity=D(2), line_total=D(50), discount_amount=0)
             for i, item in enumerate(ITEMS, 1)]
    return Row(id=9, status='paid', paid_amount=D(150), total_amount=D(150), subtotal_amount=D(150),
               tax_amount=0, service_charge_amount=0, discount_amount=0, balance_due=0, lines=lines,
               payments=[Row(tender_type='cash', amount_applied=D(30)), Row(tender_type='gcash', amount_applied=D(120))],
               refunds=[Row(id=31, approved_by_user_id=12, refund_mode='lines', refunded_amount=D(25),
                            payments=[Row(tender_type='cash', amount=D(25))],
                            lines=[Row(order_line_id=1, quantity=D(1), unit_price=D(25), discount_amount=0,
                                       item_name_snapshot='Fixture 1', refunded_line_total=D(25))])])


def project(order):
    return evidence._project([order], DAY, *evidence._bindings(mapping(), pin(mapping()), DAY))


def test_linked_refund_decreases_only_original_category_and_no_tender_allocation():
    result = project(example())
    assert result['holds'] == []
    assert result['categories']['chiller'] == dict(state='pending_accounting', pos_net_centavos=2500, verified_centavos=None)
    assert result['categories']['ice_cream']['pos_net_centavos'] == 5000
    assert 'cash' not in json.dumps(result)


@pytest.mark.parametrize('case', ['amount', 'foreign', 'overlap', 'duplicate', 'missing', 'unpaid',
                                   'room', 'unmapped', 'wrong_sku', 'adjustment', 'refund_payment'])
def test_incomplete_day_withholds_both_totals(case):
    order = example()
    refund = order.refunds[0]
    if case == 'amount': refund.refund_mode = 'amount'
    if case == 'foreign': refund.lines[0].order_line_id = 100
    if case == 'overlap': order.refunds.extend([Row(**{**vars(refund), 'id': i}) for i in [32, 33]])
    if case == 'duplicate': order.refunds.append(refund)
    if case == 'missing': refund.lines = []
    if case == 'unpaid': order.payments.pop()
    if case == 'room': order.payments[0].tender_type = 'room_charge'
    if case == 'unmapped': order.lines[0].catalog_item_id = 99
    if case == 'wrong_sku': order.lines[0].external_sku_id = None
    if case == 'adjustment': order.tax_amount = 1
    if case == 'refund_payment': refund.payments[0].amount = 30
    result = project(order)
    assert result['holds'][0]['order_id'] == 9
    assert all(x['state'] == 'unavailable' and x['pos_net_centavos'] is None for x in result['categories'].values())


def test_unpinned_or_ambiguous_bindings_rejected():
    duplicate = mapping(ITEMS + [ITEMS[0]])
    repeated = mapping().replace('"revision":', '"revision":"other","revision":')
    for raw, digest in [(mapping(), 'wrong'), (duplicate, pin(duplicate)), (repeated, pin(repeated))]:
        with pytest.raises(ValueError):
            evidence._bindings(raw, digest, DAY)


def test_disabled_and_missing_evidence_no_writes(monkeypatch):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    sql = []
    event.listen(engine, 'before_cursor_execute', lambda conn, cursor, statement, *args: sql.append(statement))
    with Session(engine) as db:
        monkeypatch.delenv('POS_CATEGORY_EVIDENCE_ENABLED', raising=False)
        assert evidence.read_pos_day(db, DAY) is None and not sql
        monkeypatch.setenv('POS_CATEGORY_EVIDENCE_ENABLED', 'true')
        monkeypatch.setenv('POS_CATEGORY_MAP_JSON', mapping())
        monkeypatch.setenv('POS_CATEGORY_MAP_SHA256', pin(mapping()))
        assert evidence.read_pos_day(db, date(2026, 12, 29)) is None and not sql
        assert evidence.read_pos_day(db, DAY)['categories']['chiller']['pos_net_centavos'] is None
        assert sql and all(s.startswith('SELECT') for s in sql)


def receipt(method='cash', category=1, oid=9):
    order = example()
    order.id, order.business_date = oid, DAY.isoformat()
    order.register_session_id, order.register_id = 22, 8
    order.primary_tender = method
    order.order_no = f'FICT-{oid}'
    order.lines = [order.lines[category-1]]
    order.paid_amount = order.total_amount = order.subtotal_amount = D('50')
    order.payments = [Row(order_id=oid, amount_applied=D('50'), amount_received=D('50'), change_given=0,
        is_cash=method=='cash', tender_type=method, accounting_financial_account_id=71,
        reference_no=None if method=='cash' else 'FICT-GCASH')]
    refund = order.refunds[0]
    refund.order_id, refund.refund_no = oid, f'FICT-R-{oid}'
    refund.register_session_id, refund.register_id = 23, 8
    refund.lines[0].order_line_id = category
    refund.lines[0].item_name_snapshot = order.lines[0].item_name_snapshot
    refund.payments = [Row(refund_id=refund.id, amount=D('25'), is_cash=method=='cash',
        tender_type=method, accounting_financial_account_id=71, reference_no=None if method=='cash' else 'REFUND-REF')]
    movements = [Row(source_order_id=oid, register_session_id=session, register_id=8, movement_type=kind,
        direction=direction, amount=D(amount), reference_no=ref, event_date=DAY.isoformat(),
        accounting_financial_account_id=71) for session,kind,direction,amount,ref in (
            (22,'cash_sale','in','50',order.order_no), (23,'refund','out','25',refund.refund_no))]
    return order, movements if method=='cash' else []


def check(orders, movements):
    return evidence._receipt_check(orders, DAY, evidence._bindings(mapping(), pin(mapping()), DAY)[1], movements)


def test_tender_checks_separate_pos_evidence_and_never_publish_money():
    cash, moves = receipt()
    gcash, _ = receipt('gcash',2,10)
    result = check([cash,gcash],moves)
    assert result['holds'] == {}
    assert result['receipts'] == {'chiller':{'cash':1,'with_refund':1}, 'ice_cream':{'gcash':1,'with_refund':1}}
    assert 'FICT' not in json.dumps(result) and 'centavos' not in json.dumps(result)
    assert check([],[])['receipts'] == {'chiller':None,'ice_cream':None}


@pytest.mark.parametrize('case', ['duplicate','wrong_drawer','wrong_session','mixed','wrong_day','unlinked',
                                   'refund_method','refund_destination','missing_reference','wrong_sku','partial_full','tender_drift'])
def test_uncertain_receipt_holds_both_categories(case):
    order, moves = receipt()
    other, _ = receipt('gcash',2,10)
    if case == 'duplicate': other.payments[0].reference_no = 'FICT 9'
    if case == 'partial_full': order.refunds[0].refund_mode = 'full'
    if case == 'tender_drift': order.primary_tender = 'gcash'
    if case == 'wrong_drawer': moves[0].accounting_financial_account_id = 72
    if case == 'wrong_session': moves[1].register_session_id = 22
    if case == 'mixed':
        order = example()
        order.business_date = DAY.isoformat()
    if case == 'wrong_day': order.business_date = '2026-12-27'
    if case == 'unlinked': moves.pop()
    if case == 'refund_method': other.refunds[0].payments[0].tender_type = 'cash'
    if case == 'refund_destination': other.refunds[0].payments[0].accounting_financial_account_id = 72
    if case == 'missing_reference': other.payments[0].reference_no = None
    if case == 'wrong_sku': order.lines[0].external_sku_id = 88
    result = check([order,other],moves)
    assert result['holds'] and all(v is None for v in result['receipts'].values())


def test_receipt_check_owner_and_scope_only(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.pool import StaticPool

    from app.api import deps, sync
    from app.db.database import get_db

    app = FastAPI()
    app.include_router(sync.router)
    actor = Row(role='staff', is_active=True, must_change_password=False)
    app.dependency_overrides[deps.get_current_user] = lambda: actor
    app.dependency_overrides[get_db] = lambda: None
    monkeypatch.setattr(deps, 'get_user_permission_keys', lambda *_: pytest.fail('must not seed roles'))
    monkeypatch.setenv('POS_CATEGORY_EVIDENCE_ENABLED','true')
    monkeypatch.setenv('POS_CATEGORY_OWNER_CHECK_ENABLED','true')
    engine = create_engine('sqlite://',poolclass=StaticPool,connect_args={'check_same_thread':False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(sync,'SessionLocal',lambda:Session(engine))
    with TestClient(app) as c:
        assert c.get('/category-check').status_code == 403
        actor.role = 'owner'
        actor.must_change_password = True
        assert c.get('/category-check').status_code == 403
        actor.must_change_password = False
        monkeypatch.delenv('POS_CATEGORY_MAP_JSON',raising=False)
        assert c.get('/category-check').status_code == 503
        raw = mapping().replace(DAY.isoformat(),sync.datetime.now(sync.ZoneInfo('Asia/Manila')).date().isoformat())
        monkeypatch.setenv('POS_CATEGORY_MAP_JSON',raw)
        monkeypatch.setenv('POS_CATEGORY_MAP_SHA256',pin(raw))
        response = c.get('/category-check')
        assert response.status_code == 200 and 'no-store' in response.headers['cache-control']
        assert response.json()['receipts'] == {'chiller':None,'ice_cream':None}
        monkeypatch.delenv('POS_CATEGORY_OWNER_CHECK_ENABLED')
        assert c.get('/category-check').status_code == 403
        monkeypatch.setenv('POS_CATEGORY_OWNER_CHECK_ENABLED','true')
        actor.is_active = False
        assert c.get('/category-check').status_code == 403
    engine.dispose()
