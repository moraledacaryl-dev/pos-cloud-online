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
