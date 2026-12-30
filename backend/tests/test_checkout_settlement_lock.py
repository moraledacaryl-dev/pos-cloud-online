"""Protect the financial settlement boundary from stale totals and direct calls."""

import asyncio
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker

from app.db.database import Base
from app.models.entities import (
    CashMovement,
    CatalogItem,
    Outlet,
    PosOrder,
    PosOrderPayment,
    Register,
    SyncOutboxEvent,
)
from app.schemas.common import (
    OrderCreate,
    OrderPaymentCreate,
    OrderPayPayload,
    RegisterSessionOpen,
)
from app.services.pos_service import create_order, create_outbox_event, open_register_session, pay_order
from app.services.sync_service import _push_payment_collection


def _draft_order():
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine, autoflush=False, future=True)()
    outlet = Outlet(code="LOCKED", name="Locked Test", business_unit="F&B", is_active=True)
    db.add(outlet)
    db.flush()
    register = Register(
        outlet_id=outlet.id,
        code="LOCKED",
        name="Locked Drawer",
        accounting_financial_account_id=1,
        is_active=True,
    )
    catalog = CatalogItem(
        menu_item_name="Coffee",
        display_name="Coffee",
        category_name="Drinks",
        module_slug="cafe",
        prep_station="bar",
        price=100,
        is_active=True,
        is_available=True,
    )
    db.add_all([register, catalog])
    db.commit()
    session = open_register_session(
        db, RegisterSessionOpen(
            register_id=register.id,
            business_date="2026-04-19",
            shift_name="AM",
            opening_float=0,
        ),
    )
    order = create_order(
        db, OrderCreate(
            register_session_id=session["id"],
            lines=[{"catalog_item_id": catalog.id, "quantity": 1, "unit_price": 100}],
        ),
    )
    return db, order["id"]


def _assert_not_settled(db, order_id):
    assert db.get(PosOrder, order_id).status == "draft"
    assert db.query(PosOrderPayment).filter(PosOrderPayment.order_id == order_id).count() == 0
    assert db.query(CashMovement).filter(CashMovement.source_order_id == order_id).count() == 0
    assert db.query(SyncOutboxEvent).filter(SyncOutboxEvent.event_type == "order.finalized").count() == 0


@pytest.mark.parametrize("applied", ["99.99", "100.01", "-1", "0"])
def test_service_rejects_invalid_tender_without_financial_side_effects(applied):
    db, order_id = _draft_order()
    try:
        with pytest.raises(ValueError, match="Payment"):
            pay_order(
                db, order_id,
                OrderPayPayload(payments=[
                    OrderPaymentCreate(tender_type="cash", amount_applied=Decimal(applied)),
                ]),
            )
        db.rollback()
        _assert_not_settled(db, order_id)
    finally:
        db.close()



@pytest.mark.parametrize("amount", ["NaN", "Infinity", "-Infinity"])
def test_service_rejects_nonfinite_tender_before_mutation(amount):
    db, order_id = _draft_order()
    try:
        # Invoke the service boundary directly to bypass Pydantic's finite check.
        payload = SimpleNamespace(payments=[SimpleNamespace(amount_applied=Decimal(amount))])
        with pytest.raises(ValueError, match="finite"):
            pay_order(db, order_id, payload)
        db.rollback()
        _assert_not_settled(db, order_id)
    finally:
        db.close()


def test_service_rejects_split_overpayment_without_cash_or_accounting_events():
    db, order_id = _draft_order()
    try:
        with pytest.raises(ValueError, match="exactly equal"):
            pay_order(db, order_id, OrderPayPayload(payments=[
                OrderPaymentCreate(tender_type="cash", amount_applied=60),
                OrderPaymentCreate(tender_type="gcash", amount_applied=50, reference_no="GC-OVER",
                                   accounting_financial_account_id=2),
            ]))
        db.rollback()
        _assert_not_settled(db, order_id)
    finally:
        db.close()


def test_checkout_reloads_cached_order_total_under_lock_before_settlement():
    db, order_id = _draft_order()
    try:
        cached = db.get(PosOrder, order_id)
        assert cached.total_amount == 100
        # Deliberately leave the ORM identity map stale, as a preflight request
        # can be after a concurrent edit. A locked read must refresh this object.
        db.execute(
            update(PosOrder).where(PosOrder.id == order_id)
            .values(total_amount=200)
            .execution_options(synchronize_session=False)
        )
        assert cached.total_amount == 100
        with pytest.raises(ValueError, match="exactly equal"):
            pay_order(db, order_id, OrderPayPayload(payments=[
                OrderPaymentCreate(tender_type="cash", amount_applied=100),
            ]))
        assert cached.total_amount == 200
        db.rollback()
        _assert_not_settled(db, order_id)
        assert db.get(PosOrder, order_id).total_amount == 100
    finally:
        db.close()


def test_checkout_cannot_settle_cancelled_order_via_internal_service():
    db, order_id = _draft_order()
    try:
        row = db.get(PosOrder, order_id)
        row.status = "cancelled"
        db.commit()
        with pytest.raises(ValueError, match="cannot be paid"):
            pay_order(db, order_id, OrderPayPayload(payments=[
                OrderPaymentCreate(tender_type="cash", amount_applied=100),
            ]))
        db.rollback()
        assert db.get(PosOrder, order_id).status == "cancelled"
        assert db.query(PosOrderPayment).filter(PosOrderPayment.order_id == order_id).count() == 0
    finally:
        db.close()


@pytest.mark.parametrize(
    ("payments", "message"),
    [
        (
            [OrderPaymentCreate(
                tender_type="cash", amount_applied=Decimal("99.995"),
                amount_received=Decimal("100.00"),
            )],
            "fractions of a cent",
        ),
        (
            [OrderPaymentCreate(
                tender_type="cash", amount_applied=100, amount_received=99,
            )],
            "Cash amount received cannot be lower",
        ),
        (
            [OrderPaymentCreate(
                tender_type="gcash", amount_applied=100,
                amount_received=99, reference_no="GC-MISMATCH",
                accounting_financial_account_id=2,
            )],
            "Non-cash amount received must equal",
        ),
        (
            [OrderPaymentCreate(
                tender_type="gcash", amount_applied=100,
                amount_received=100, accounting_financial_account_id=2,
            )],
            "requires a transaction reference",
        ),
        (
            [
                OrderPaymentCreate(
                    tender_type="gcash", amount_applied=50, amount_received=50,
                    reference_no="GC-SAME", accounting_financial_account_id=2,
                ),
                OrderPaymentCreate(
                    tender_type="gcash", amount_applied=50, amount_received=50,
                    reference_no="gc-same", accounting_financial_account_id=2,
                ),
            ],
            "Duplicate tender references",
        ),
        (
            [OrderPaymentCreate(
                tender_type="room_charge", amount_applied=100,
            )],
            "Room charge requires a selected booking or room number",
        ),
        (
            [OrderPaymentCreate(
                tender_type="cash", amount_applied=100,
                amount_received=Decimal("100.005"),
            )],
            "fractions of a cent",
        ),
    ],
)
def test_direct_settlement_enforces_full_tender_rules_before_any_mutations(
    payments, message,
):
    db, order_id = _draft_order()
    try:
        # Bypass the API's validator deliberately: the locked service boundary
        # must reject invalid tender metadata before rows or outbox writes.
        with pytest.raises(ValueError, match=message):
            pay_order(db, order_id, OrderPayPayload(payments=payments))
        db.rollback()
        _assert_not_settled(db, order_id)
        assert db.query(SyncOutboxEvent).filter(
            SyncOutboxEvent.aggregate_id == order_id,
        ).count() == 0
    finally:
        db.close()


def test_direct_settlement_keeps_valid_exact_cent_split_tenders():
    db, order_id = _draft_order()
    try:
        result = pay_order(
            db, order_id, OrderPayPayload(payments=[
                OrderPaymentCreate(
                    tender_type="cash", amount_applied=Decimal("60.00"),
                    amount_received=Decimal("100.00"),
                ),
                OrderPaymentCreate(
                    tender_type="gcash", amount_applied=Decimal("40.00"),
                    amount_received=Decimal("40.00"),
                    reference_no="GC-VALID-14",
                    accounting_financial_account_id=2,
                ),
            ]),
        )
        assert result["status"] == "paid"
        assert db.query(PosOrderPayment).filter(
            PosOrderPayment.order_id == order_id,
        ).count() == 2
        assert db.query(CashMovement).filter(
            CashMovement.source_order_id == order_id,
        ).count() == 1
    finally:
        db.close()


class _FictionalAccounting:
    def __init__(self):
        self.receipts = []

    async def get(self, *args, **kwargs):
        pytest.fail("Review-only receipt transport must not use a GET duplicate lookup")

    async def post(self, url, json):
        self.receipts.append((url, json))
        return SimpleNamespace(status_code=200)


def _send_collection(payload):
    client = _FictionalAccounting()
    response = asyncio.run(_push_payment_collection(
        client, "https://accounting.invalid/api",
        {"current_erp_cashflow_path": "/integrations/pos-review/cashflow"}, payload,
    ))
    assert response.status_code == 200
    assert len(client.receipts) == 1
    url, body = client.receipts[0]
    assert url == "https://accounting.invalid/api/integrations/pos-review/cashflow"
    return body


def test_new_online_receipt_links_original_order_not_payment_row():
    db, order_id = _draft_order()
    try:
        result = pay_order(
            db, order_id, OrderPayPayload(payments=[
                OrderPaymentCreate(tender_type="cash", amount_applied=60, amount_received=60),
                OrderPaymentCreate(
                    tender_type="gcash", amount_applied=40, amount_received=40,
                    reference_no="GC-SOURCE-ORDER", accounting_financial_account_id=2,
                ),
            ]),
        )
        payment = db.query(PosOrderPayment).filter_by(order_id=order_id, tender_type="gcash").one()
        event = db.query(SyncOutboxEvent).filter_by(event_type="payment.collected").one()
        payload = json.loads(event.payload_json)
        assert payment.id != order_id  # split tender distinguishes the two identities
        assert event.aggregate_type == "order_payment"
        assert event.aggregate_id == payment.id
        assert event.idempotency_key == f"payment.collected:{payment.id}"
        assert payload["id"] == payload["order_id"] == order_id == 1
        assert payload["payment"]["id"] == payment.id
        assert result["order_no"] == payload["order_no"] == "POS-20260419-000001"

        # Literal producer payload consumed by the paired Accounting replay test.
        expected = {
            "transaction_date": "2026-04-19", "direction": "in", "financial_account_id": 2,
            "module": "restaurant", "category": "POS Settlement", "subcategory": "gcash",
            "level3_item": "Order POS-20260419-000001", "amount": 40.0,
            "payment_method": "gcash", "reference_no": "GC-SOURCE-ORDER",
            "counterparty_name": "Walk-in Guest", "notes": "POS gcash settlement for POS-20260419-000001",
            "linked_record_type": "pos_order_payment", "linked_record_id": 1,
            "bir_include": False, "status": "posted", "auto_post_accounting": False,
            "allow_overdraw": True, "external_source": "dedicated_pos_cloud", "external_id": "GC-SOURCE-ORDER",
        }
        assert _send_collection(payload) == expected
        assert _send_collection(payload) == expected  # identical retries retain paper/provider identity
        db.refresh(event)
        event_payload = event.payload_json
        assert json.loads(event_payload) == payload
        assert db.query(SyncOutboxEvent).filter_by(event_type="payment.collected").count() == 1
    finally:
        db.close()


def test_legacy_receipt_payload_is_not_enriched_or_rewritten_on_replay():
    db, _ = _draft_order()
    try:
        legacy = {
            "id": 12, "order_no": "POS-FICT-12", "business_date": "2026-04-19",
            "payment": {
                "id": 91, "tender_type": "gcash", "reference_no": "GC-LEGACY",
                "amount_applied": 40, "accounting_financial_account_id": 2,
            },
        }
        args = dict(aggregate_type="order_payment", aggregate_id=91, event_type="payment.collected",
                    idempotency_key="payment.collected:91")
        event = create_outbox_event(db, payload=legacy, **args)
        event.status = "failed"
        db.commit()
        original_bytes = event.payload_json
        assert create_outbox_event(db, payload=dict(reversed(list(legacy.items()))), **args).id == event.id
        assert event.status == "failed"
        with pytest.raises(ValueError, match="Collected payment evidence changed"):
            create_outbox_event(db, payload={**legacy, "order_id": 12}, **args)
        db.rollback()
        db.refresh(event)
        assert event.payload_json == original_bytes and event.status == "failed"
        assert db.query(SyncOutboxEvent).filter_by(event_type="payment.collected").count() == 1
        old_body = _send_collection(json.loads(event.payload_json))
        assert old_body["linked_record_id"] is None
        assert old_body["external_id"] == old_body["reference_no"] == "GC-LEGACY"
    finally:
        db.close()
