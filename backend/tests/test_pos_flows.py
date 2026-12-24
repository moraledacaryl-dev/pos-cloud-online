import json
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.services.pos_service as pos_service
from app.db.database import Base
from app.models.entities import (
    AuditLog,
    CashMovement,
    CatalogItem,
    ManagerApproval,
    Outlet,
    PosOrder,
    PosOrderLine,
    Register,
    RegisterSession,
    RoomChargePosting,
    SyncOutboxEvent,
)
from app.schemas.common import (
    CashMovementCreate,
    CatalogItemCreate,
    CatalogItemUpdate,
    InHouseBookingSnapshotCreate,
    OrderCreate,
    OrderPaymentCreate,
    OrderPayPayload,
    OrderUpdate,
    OrderVoidPayload,
    RefundCreate,
    RegisterSessionClose,
    RegisterSessionOpen,
    RoomChargePostingStatusUpdate,
)
from app.services.pos_service import (
    close_register_session,
    create_cash_movement,
    create_catalog_item,
    create_in_house_booking_snapshot,
    create_order,
    create_outbox_event,
    create_refund,
    list_kitchen_lines,
    merge_order_table,
    open_register_session,
    pay_order,
    set_order_status,
    transfer_order_table,
    update_catalog_item,
    update_order,
    update_room_charge_posting_status,
    void_order,
)


def make_session():
    engine = create_engine('sqlite:///:memory:', future=True)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    Base.metadata.create_all(bind=engine)
    return TestingSession()


def seed_register(db):
    outlet = Outlet(code='RESTO', name='Restaurant', business_unit='F&B', is_active=True)
    db.add(outlet)
    db.commit()
    db.refresh(outlet)
    register = Register(outlet_id=outlet.id, code='MAIN', name='Main Drawer', accounting_financial_account_id=1, accounting_financial_account_code='CASH-RESTO', is_active=True)
    db.add(register)
    db.commit()
    db.refresh(register)
    return register


def seed_catalog(db):
    item = CatalogItem(menu_item_name='Burger', display_name='Burger', category_name='Meals', module_slug='restaurant', prep_station='kitchen', price=100, is_active=True, is_available=True)
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def seed_table_order(db, session_id, item_id, table_label, *, guest_name='Guest', status='draft', service_area='Lobby', seat_count=None):
    order = create_order(db, OrderCreate(
        register_session_id=session_id,
        guest_name=guest_name,
        service_area=service_area,
        table_label=table_label,
        seat_count=seat_count,
        lines=[{'catalog_item_id': item_id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}],
    ))
    row = db.get(PosOrder, order['id'])
    row.status = status
    db.add(row)
    db.commit()
    return order


def seed_manager(db):
    from app.models.entities import User
    from app.services.auth_service import hash_password

    user = User(username='manager1', full_name='Manager One', hashed_password=hash_password('secret123'), role='manager', is_active=True)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_hold_resume_update_and_pay_same_order():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=500, opening_note='open'))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Caryl', table_label='T1', lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}]))
    set_order_status(db, order['id'], 'held')
    set_order_status(db, order['id'], 'draft')
    updated = update_order(db, order['id'], OrderUpdate(lines=[{'catalog_item_id': item.id, 'quantity': 2, 'unit_price': 100, 'discount_amount': 0}]))
    paid = pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(tender_type='cash', amount_applied=200, amount_received=200)]))
    assert updated['id'] == order['id']
    assert paid['id'] == order['id']
    assert paid['status'] == 'paid'
    assert paid['total_amount'] == 200
    assert order['created_at'].endswith('Z')
    assert paid['updated_at'].endswith('Z')


def test_strict_environment_rejects_order_on_stale_business_date(monkeypatch):
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    monkeypatch.setattr(pos_service.settings, 'environment', 'staging')
    monkeypatch.setattr(pos_service, 'today_iso', lambda: '2026-09-03')
    session = open_register_session(
        db,
        RegisterSessionOpen(register_id=register.id, business_date='2026-09-02', shift_name='AM', opening_float=0),
    )

    assert session['is_stale'] is True
    assert session['session_age_days'] >= 1
    with pytest.raises(ValueError, match='session is stale'):
        create_order(
            db,
            OrderCreate(
                register_session_id=session['id'],
                lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}],
            ),
        )


def test_non_cash_payment_creates_settlement_outbox():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Guest', lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}]))
    pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(tender_type='gcash', amount_applied=100, amount_received=100, accounting_financial_account_id=2, reference_no='GC-1')]))
    events = db.query(SyncOutboxEvent).all()
    assert any(e.event_type == 'payment.collected' for e in events)
    assert any(e.event_type == 'order.finalized' for e in events)


def test_void_order_creates_void_outbox():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    manager = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Guest', lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}]))
    pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(tender_type='cash', amount_applied=100, amount_received=100)]))
    voided = void_order(db, order['id'], 'Customer cancelled', user_id=manager.id, approved_by_user_id=manager.id)
    assert voided['status'] == 'voided'
    events = db.query(SyncOutboxEvent).all()
    assert any(e.event_type == 'order.voided' for e in events)


def test_full_cash_refund_creates_cash_out_and_refund_record():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    manager = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Guest', lines=[{'catalog_item_id': item.id, 'quantity': 2, 'unit_price': 100, 'discount_amount': 0}]))
    pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(tender_type='cash', amount_applied=200, amount_received=200)]))

    refund = create_refund(db, order['id'], RefundCreate(refund_mode='full', reason_code='guest_request', reason_text='Guest changed mind', approved_by_user_id=manager.id), cashier_user_id=manager.id)

    assert refund['refunded_amount'] == 200
    assert refund['approved_by_user_id'] == manager.id
    assert refund['payments'][0]['tender_type'] == 'cash'
    assert db.get(PosOrder, order['id']).kitchen_status == 'voided'
    assert list_kitchen_lines(db, station='kitchen') == []
    events = db.query(SyncOutboxEvent).all()
    assert any(e.event_type == 'cash_movement.created' for e in events)


def test_partial_line_refund_allocates_non_cash_refund_event():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    manager = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Guest', lines=[{'catalog_item_id': item.id, 'quantity': 2, 'unit_price': 100, 'discount_amount': 0}]))
    paid = pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(tender_type='gcash', amount_applied=200, amount_received=200, accounting_financial_account_id=2, reference_no='GC-2')]))

    line_id = paid['lines'][0]['id']
    refund = create_refund(db, order['id'], RefundCreate(refund_mode='lines', reason_code='wrong_item', approved_by_user_id=manager.id, lines=[{'order_line_id': line_id, 'quantity': 1}]), cashier_user_id=manager.id)

    assert refund['refunded_amount'] == 100
    assert refund['lines'][0]['quantity'] == 1
    kitchen_rows = list_kitchen_lines(db, station='kitchen')
    assert kitchen_rows[0]['quantity'] == 1
    assert kitchen_rows[0]['refunded_quantity'] == 1
    events = db.query(SyncOutboxEvent).all()
    assert any(e.event_type == 'payment.refunded' for e in events)



def test_duplicate_refund_lines_cannot_exceed_original_quantity():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    manager = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Guest', lines=[{'catalog_item_id': item.id, 'quantity': 2, 'unit_price': 100, 'discount_amount': 0}]))
    paid = pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(tender_type='gcash', amount_applied=200, amount_received=200, accounting_financial_account_id=2, reference_no='GC-3')]))
    line_id = paid['lines'][0]['id']

    with pytest.raises(ValueError, match='quantity'):
        create_refund(db, order['id'], RefundCreate(
            refund_mode='lines', reason_code='wrong_item', approved_by_user_id=manager.id,
            lines=[{'order_line_id': line_id, 'quantity': 2}, {'order_line_id': line_id, 'quantity': 1}],
        ), cashier_user_id=manager.id)

    assert list_kitchen_lines(db, station='kitchen')[0]['quantity'] == 2


def test_duplicate_refund_lines_within_quantity_leave_correct_kitchen_balance():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    manager = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Guest', lines=[{'catalog_item_id': item.id, 'quantity': 3, 'unit_price': 100, 'discount_amount': 0}]))
    paid = pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(tender_type='gcash', amount_applied=300, amount_received=300, accounting_financial_account_id=2, reference_no='GC-4')]))
    line_id = paid['lines'][0]['id']
    refund = create_refund(db, order['id'], RefundCreate(
        refund_mode='lines', reason_code='wrong_item', approved_by_user_id=manager.id,
        lines=[{'order_line_id': line_id, 'quantity': 1}, {'order_line_id': line_id, 'quantity': 1}],
    ), cashier_user_id=manager.id)

    assert refund['refunded_amount'] == 200
    kitchen_rows = list_kitchen_lines(db, station='kitchen')
    assert len(kitchen_rows) == 1
    assert kitchen_rows[0]['quantity'] == 1
    assert kitchen_rows[0]['refunded_quantity'] == 2



def test_deferred_refund_can_rollback_financial_and_accounting_outbox_changes():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    manager = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Guest', lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}]))
    pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(tender_type='gcash', amount_applied=100, amount_received=100, accounting_financial_account_id=2, reference_no='GC-ROLLBACK')]))
    before_events = db.query(SyncOutboxEvent).count()
    # A deferred refund must never invoke Session.commit internally.
    original_commit = db.commit
    def reject_early_commit():
        raise AssertionError('Deferred refund unexpectedly committed the transaction')
    db.commit = reject_early_commit

    refund = create_refund(db, order['id'], RefundCreate(
        refund_mode='lines', reason_code='wrong_item', approved_by_user_id=manager.id,
        lines=[{'order_line_id': order['lines'][0]['id'], 'quantity': 1}],
    ), cashier_user_id=manager.id, commit=False)
    assert refund['refunded_amount'] == 100
    assert db.query(SyncOutboxEvent).count() > before_events

    db.commit = original_commit
    db.rollback()
    db.expire_all()
    assert db.query(pos_service.Refund).filter(pos_service.Refund.order_id == order['id']).count() == 0
    assert db.query(SyncOutboxEvent).count() == before_events



def test_full_amount_refund_removes_order_from_active_kitchen_queue():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    manager = seed_manager(db)
    session = open_register_session(
        db,
        RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'),
    )
    order = create_order(
        db,
        OrderCreate(
            register_session_id=session['id'],
            guest_name='Guest',
            lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}],
        ),
    )
    pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(tender_type='cash', amount_applied=100, amount_received=100)]))

    create_refund(
        db,
        order['id'],
        RefundCreate(refund_mode='amount', amount=100, reason_code='guest_request', approved_by_user_id=manager.id),
        cashier_user_id=manager.id,
    )

    assert db.get(PosOrder, order['id']).kitchen_status == 'voided'
    assert list_kitchen_lines(db, station='kitchen') == []


def test_room_charge_marks_order_as_folio_pending_and_not_paid():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Room 201', lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}]))

    settled = pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(tender_type='room_charge', amount_applied=100, reference_no='RM-201', room_charge_room_number='201')]))

    assert settled['status'] == 'folio_pending'
    assert settled['paid_amount'] == 0
    assert settled['settled_amount'] == 0
    assert settled['folio_pending_amount'] == 100
    assert settled['balance_due'] == 0
    assert settled['payment_breakdown'][0]['settlement_state'] == 'pending_folio_post'
    events = db.query(SyncOutboxEvent).all()
    assert not any(e.event_type == 'payment.folio_pending' for e in events)
    assert sum(e.event_type == 'room_charge.request_created' for e in events) == 1
    assert any(e.event_type == 'order.finalized' for e in events)


def test_mixed_cash_and_room_charge_tracks_only_immediate_settlement_as_paid_amount():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Room 305', lines=[{'catalog_item_id': item.id, 'quantity': 2, 'unit_price': 100, 'discount_amount': 0}]))

    settled = pay_order(db, order['id'], OrderPayPayload(payments=[
        OrderPaymentCreate(tender_type='cash', amount_applied=50, amount_received=50),
        OrderPaymentCreate(tender_type='room_charge', amount_applied=150, reference_no='RM-305', room_charge_room_number='305'),
    ]))

    assert settled['status'] == 'folio_pending'
    assert settled['paid_amount'] == 50
    assert settled['settled_amount'] == 50
    assert settled['folio_pending_amount'] == 150
    assert settled['balance_due'] == 0
    events = db.query(SyncOutboxEvent).all()
    assert any(e.event_type == 'cash_movement.created' for e in events)
    assert not any(e.event_type == 'payment.folio_pending' for e in events)
    assert sum(e.event_type == 'room_charge.request_created' for e in events) == 1



def test_room_charge_creates_dedicated_posting_record_from_snapshot():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    snapshot = create_in_house_booking_snapshot(db, InHouseBookingSnapshotCreate(stay_date='2026-04-19', room_number='201', guest_name='Juan Dela Cruz', guest_label='Rm 201 · Juan Dela Cruz', arrival_date='2026-04-18', departure_date='2026-04-20', booking_status='in_house', beds24_booking_id='B24-201'))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Juan Dela Cruz', lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}]))

    settled = pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(tender_type='room_charge', amount_applied=100, reference_no='RM-201', room_charge_service_type='room_service', room_charge_booking_snapshot_id=snapshot['id'])]))

    posting = db.query(RoomChargePosting).first()
    assert posting is not None
    assert posting.room_number == '201'
    assert posting.guest_label == 'Rm 201 · Juan Dela Cruz'
    assert posting.beds24_booking_id == 'B24-201'
    assert posting.posting_status == 'pending_frontdesk_post'
    assert settled['room_charge_postings'][0]['posting_status'] == 'pending_frontdesk_post'


def test_room_charge_refund_creates_reversal_posting_and_outbox_event():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    manager = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Room 207', lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}]))
    pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(tender_type='room_charge', amount_applied=100, room_charge_booking_date='2026-04-19', room_charge_service_date='2026-04-19', room_charge_room_number='207', room_charge_guest_label='Rm 207 Test Guest')]))

    refund = create_refund(db, order['id'], RefundCreate(refund_mode='full', reason_code='guest_request', reason_text='Guest adjustment', approved_by_user_id=manager.id), cashier_user_id=manager.id)

    postings = db.query(RoomChargePosting).order_by(RoomChargePosting.id.asc()).all()
    assert refund['refunded_amount'] == 100
    assert len(postings) == 2
    original, reversal = postings
    assert reversal.order_payment_id is None
    assert reversal.charge_amount == -100
    assert reversal.booking_date == original.booking_date == '2026-04-19'
    assert reversal.service_date == original.service_date == '2026-04-19'
    event = db.query(SyncOutboxEvent).filter(SyncOutboxEvent.aggregate_type == 'room_charge_posting', SyncOutboxEvent.aggregate_id == reversal.id, SyncOutboxEvent.event_type == 'room_charge.request_created').one()
    event_payload = json.loads(event.payload_json)
    assert event_payload['room_charge_posting']['charge_amount'] == -100
    assert event_payload['reverses_source_type'] == 'pos_room_charge'
    assert event_payload['reverses_source_id'] == original.id


def test_synced_catalog_items_only_allow_local_availability_override():
    db = make_session()
    item = CatalogItem(external_menu_item_id=11, external_sku_id=22, menu_item_name='Burger', display_name='Burger', category_name='Meals', module_slug='restaurant', prep_station='kitchen', price=100, is_active=True, is_available=True)
    db.add(item)
    db.commit()
    db.refresh(item)

    sold_out = update_catalog_item(db, item.id, CatalogItemUpdate(is_available=False))
    assert sold_out['is_available'] is False
    assert sold_out['availability_override'] is False

    restored = update_catalog_item(db, item.id, CatalogItemUpdate(is_available=True))
    assert restored['is_available'] is True
    assert restored['availability_override'] is None

    try:
        update_catalog_item(db, item.id, CatalogItemUpdate(price=150))
        assert False, 'synced catalog price edit should fail'
    except ValueError as exc:
        assert 'Inventory owns synced catalog details' in str(exc)


def test_table_transfer_and_merge_are_atomic_backend_operations():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    source = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Source', table_label='T1', lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}]))
    target = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Target', table_label='T2', lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}]))

    manager = seed_manager(db)

    transferred = transfer_order_table(db, source['id'], 'T3', user_id=manager.id)
    assert transferred['table_label'] == 'T3'

    merged = merge_order_table(db, source['id'], 'T2', user_id=manager.id)
    assert merged['id'] == target['id']
    assert len(merged['lines']) == 2
    assert merged['total_amount'] == 200
    source_row = db.get(PosOrder, source['id'])
    assert source_row.status == 'merged'
    assert source_row.kitchen_status == 'merged'
    assert source_row.void_reason is None
    assert 'Merged into' in (source_row.note or '')
    audits = {row.action: row for row in db.query(AuditLog).filter(AuditLog.action.in_(['order.table_transferred', 'order.table_merged'])).all()}
    assert audits['order.table_transferred'].actor_user_id == manager.id
    assert audits['order.table_merged'].actor_user_id == manager.id


def test_table_transfer_blocks_all_active_target_statuses():
    active_statuses = ['draft', 'held', 'open', 'sent', 'served', 'unpaid']
    for status in active_statuses:
        db = make_session()
        register = seed_register(db)
        item = seed_catalog(db)
        session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name=f'AM-{status}', opening_float=0, opening_note='open'))
        source = seed_table_order(db, session['id'], item.id, 'T1', guest_name='Source')
        seed_table_order(db, session['id'], item.id, 'T2', guest_name='Target', status=status)

        with pytest.raises(ValueError, match='already has an active order'):
            transfer_order_table(db, source['id'], 'T2')


def test_table_transfer_allows_inactive_target_statuses():
    inactive_statuses = ['paid', 'voided', 'cancelled', 'refunded', 'merged', 'closed', 'folio_pending']
    for status in inactive_statuses:
        db = make_session()
        register = seed_register(db)
        item = seed_catalog(db)
        session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name=f'PM-{status}', opening_float=0, opening_note='open'))
        source = seed_table_order(db, session['id'], item.id, 'T1', guest_name='Source')
        seed_table_order(db, session['id'], item.id, 'T2', guest_name='Inactive Target', status=status)

        transferred = transfer_order_table(db, source['id'], 'T2')
        assert transferred['table_label'] == 'T2'


def test_table_merge_uses_same_active_status_matrix_as_frontend():
    active_statuses = ['draft', 'held', 'open', 'sent', 'served', 'unpaid']
    for status in active_statuses:
        db = make_session()
        register = seed_register(db)
        item = seed_catalog(db)
        session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name=f'MG-{status}', opening_float=0, opening_note='open'))
        source = seed_table_order(db, session['id'], item.id, 'T1', guest_name='Source', status='sent')
        target = seed_table_order(db, session['id'], item.id, 'T2', guest_name='Target', status=status)

        merged = merge_order_table(db, source['id'], 'T2')
        assert merged['id'] == target['id']
        assert len(merged['lines']) == 2
        assert db.get(PosOrder, source['id']).status == 'merged'

    inactive_statuses = ['paid', 'voided', 'cancelled', 'refunded', 'merged', 'closed', 'folio_pending']
    for status in inactive_statuses:
        db = make_session()
        register = seed_register(db)
        item = seed_catalog(db)
        session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name=f'MG-NO-{status}', opening_float=0, opening_note='open'))
        source = seed_table_order(db, session['id'], item.id, 'T1', guest_name='Source')
        seed_table_order(db, session['id'], item.id, 'T2', guest_name='Inactive Target', status=status)

        with pytest.raises(ValueError, match='does not have an active order'):
            merge_order_table(db, source['id'], 'T2')



def test_room_charge_status_updates_track_posting_and_payment_dates_separately():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Room 305', lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}]))
    pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(tender_type='room_charge', amount_applied=100, room_charge_service_type='signed_from_cafe', room_charge_booking_date='2026-04-19', room_charge_service_date='2026-04-19', room_charge_room_number='305', room_charge_guest_label='Rm 305 · Maria Santos', room_charge_order_source='restaurant')]))

    posting = db.query(RoomChargePosting).first()
    posted = update_room_charge_posting_status(db, posting.id, RoomChargePostingStatusUpdate(posting_status='posted_to_beds24', beds24_posting_reference='INV-305', payment_date='2026-04-20', later_payment_status='settled'))
    posted_row = db.get(RoomChargePosting, posting.id)

    assert posted['posting_status'] == 'posted_to_beds24'
    assert posted['beds24_posting_reference'] == 'INV-305'
    assert posted['posted_to_beds24_at'] is not None
    assert posted['payment_date'] is None
    assert posted_row.payment_date is None
    assert posted_row.later_payment_status == 'pending'

    settled = update_room_charge_posting_status(db, posting.id, RoomChargePostingStatusUpdate(posting_status='settled_at_frontdesk', payment_date='2026-04-20', later_payment_status='settled'))
    assert settled['posting_status'] == 'settled_at_frontdesk'
    assert settled['payment_date'] == '2026-04-20'
    assert settled['later_payment_status'] == 'settled'
    assert settled['settled_at_frontdesk_at'] is not None


def test_create_outbox_event_does_not_commit_inside_larger_workflow():
    db = make_session()
    create_outbox_event(db, aggregate_type='order', aggregate_id=123, event_type='order.test', payload={'ok': True})
    assert db.query(SyncOutboxEvent).count() == 1
    db.rollback()
    assert db.query(SyncOutboxEvent).count() == 0


def test_local_only_order_outbox_is_suppressed_instead_of_blocked():
    db = make_session()
    row = create_outbox_event(
        db,
        aggregate_type='order',
        aggregate_id=124,
        event_type='order.finalized',
        payload={'lines': [{'item_name_snapshot': 'OPERATIONAL TEST', 'external_menu_item_id': None}]},
    )

    assert row.status == 'suppressed'
    assert 'POS-local catalog line' in row.last_error


def test_discount_order_rolls_back_if_approval_record_fails(monkeypatch):
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    manager = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))

    def fail_approval(*_args, **_kwargs):
        raise RuntimeError('approval store unavailable')

    monkeypatch.setattr(pos_service, 'create_manager_approval', fail_approval)
    with pytest.raises(ValueError, match='Manager approval could not be recorded'):
        create_order(db, OrderCreate(register_session_id=session['id'], approved_by_user_id=manager.id, guest_name='Discount Guest', service_area='Lobby', table_label='L1', lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 10}]), user_id=manager.id)
    db.rollback()
    assert db.query(PosOrder).count() == 0


def test_void_order_does_not_commit_if_approval_record_fails(monkeypatch):
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    manager = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Void Guest', service_area='Lobby', table_label='L1', lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}]), user_id=manager.id)

    def fail_approval(*_args, **_kwargs):
        raise RuntimeError('approval store unavailable')

    monkeypatch.setattr(pos_service, 'create_manager_approval', fail_approval)
    with pytest.raises(ValueError, match='Manager approval could not be recorded'):
        void_order(db, order['id'], 'test failure', user_id=manager.id, approved_by_user_id=manager.id)
    db.rollback()
    assert db.get(PosOrder, order['id']).status == 'draft'


def test_room_charge_write_off_does_not_commit_if_approval_record_fails(monkeypatch):
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    manager = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Room 301', lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}]), user_id=manager.id)
    pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(tender_type='room_charge', amount_applied=100, room_charge_room_number='301', room_charge_guest_label='Rm 301 · Guest')]), user_id=manager.id)
    posting = db.query(RoomChargePosting).first()
    update_room_charge_posting_status(db, posting.id, RoomChargePostingStatusUpdate(posting_status='posted_to_beds24', beds24_posting_reference='INV-301'), user_id=manager.id)

    def fail_approval(*_args, **_kwargs):
        raise RuntimeError('approval store unavailable')

    monkeypatch.setattr(pos_service, 'create_manager_approval', fail_approval)
    with pytest.raises(ValueError, match='Manager approval could not be recorded'):
        update_room_charge_posting_status(db, posting.id, RoomChargePostingStatusUpdate(posting_status='written_off', note='test failure'), user_id=manager.id, approved_by_user_id=manager.id)
    db.rollback()
    assert db.get(RoomChargePosting, posting.id).posting_status == 'posted_to_beds24'


def test_cash_paid_out_does_not_commit_if_approval_record_fails(monkeypatch):
    db = make_session()
    register = seed_register(db)
    manager = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=500, opening_note='open'))

    def fail_approval(*_args, **_kwargs):
        raise RuntimeError('approval store unavailable')

    monkeypatch.setattr(pos_service, 'create_manager_approval', fail_approval)
    with pytest.raises(ValueError, match='Manager approval could not be recorded'):
        create_cash_movement(db, CashMovementCreate(register_session_id=session['id'], direction='out', movement_type='paid_out', category='Emergency Purchase', amount=25, approved_by_user_id=manager.id), approved_by_user_id=manager.id)
    db.rollback()
    assert db.query(CashMovement).count() == 1  # opening float remains, paid-out was not committed
    assert not db.query(CashMovement).filter(CashMovement.movement_type == 'paid_out').first()


def test_merge_blocks_partially_paid_source_order():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    source = seed_table_order(db, session['id'], item.id, 'T1', guest_name='Source', service_area='Lobby')
    seed_table_order(db, session['id'], item.id, 'T2', guest_name='Target', service_area='Lobby')
    source_row = db.get(PosOrder, source['id'])
    source_row.paid_amount = 10
    source_row.status = 'unpaid'
    db.add(source_row)
    db.commit()

    with pytest.raises(ValueError, match='Partially paid orders cannot be merged'):
        merge_order_table(db, source['id'], 'T2', target_service_area='Lobby')


def test_merge_adds_pax_and_preserves_source_guest_in_note():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    source = seed_table_order(db, session['id'], item.id, 'G1', guest_name='Garcia Family', service_area='Garden', seat_count=3)
    target = seed_table_order(db, session['id'], item.id, 'G2', guest_name='Target', service_area='Garden', seat_count=2)

    merged = merge_order_table(db, source['id'], 'G2', target_service_area='Garden')

    assert merged['id'] == target['id']
    assert merged['seat_count'] == 5
    assert 'Garcia Family' in (merged['note'] or '')
    assert 'Pax: 3' in (merged['note'] or '')


def test_transfer_and_merge_use_service_area_with_duplicate_table_codes():
    db = make_session()
    register = seed_register(db)
    item = seed_catalog(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0, opening_note='open'))
    lobby_target = seed_table_order(db, session['id'], item.id, 'T1', guest_name='Lobby Target', service_area='Lobby')
    garden_target = seed_table_order(db, session['id'], item.id, 'T1', guest_name='Garden Target', service_area='Garden')
    source = seed_table_order(db, session['id'], item.id, 'T2', guest_name='Garden Source', service_area='Garden')

    merged = merge_order_table(db, source['id'], 'T1', target_service_area='Garden')
    assert merged['id'] == garden_target['id']
    assert merged['id'] != lobby_target['id']

    transfer_source = seed_table_order(db, session['id'], item.id, 'T3', guest_name='Transfer Source', service_area='Lobby')
    transferred = transfer_order_table(db, transfer_source['id'], 'T2', target_service_area='Garden')
    assert transferred['service_area'] == 'Garden'
    assert transferred['table_label'] == 'T2'


def test_checkout_enforces_generic_conditional_price_and_legacy_fallback():
    from app.models.entities import SystemSetting
    db = make_session()
    register = seed_register(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0))
    drink = CatalogItem(menu_item_name='Drink', display_name='Drink', category_name='Cafe', module_slug='cafe', prep_station='bar', price=50, pricing_role='drink', pricing_tags_json='["qualifier"]', is_active=True, is_available=True)
    pastry = CatalogItem(menu_item_name='Pastry', display_name='Pastry', category_name='Cafe', module_slug='cafe', prep_station='kitchen', price=100, with_drink_price=90, pricing_role='pastry', pricing_tags_json='["target"]', conditional_prices_json='[{"rule_id":"combo","price":"80"}]', is_active=True, is_available=True)
    legacy = CatalogItem(menu_item_name='Legacy', display_name='Legacy', category_name='Cafe', module_slug='cafe', prep_station='kitchen', price=100, with_drink_price=90, pricing_role='pastry', pricing_tags_json='[]', conditional_prices_json='[]', is_active=True, is_available=True)
    db.add_all([drink, pastry, legacy, SystemSetting(key='catalog_sync', value_json=json.dumps({'pricing_rules':[{'id':'combo','qualifier_tag':'qualifier','target_tag':'target','priority':100}]}))])
    db.commit()
    lines = [{'catalog_item_id': drink.id, 'quantity': 1, 'unit_price': 50}, {'catalog_item_id': pastry.id, 'quantity': 1, 'unit_price': 80}, {'catalog_item_id': legacy.id, 'quantity': 1, 'unit_price': 90}]
    order = create_order(db, OrderCreate(register_session_id=session['id'], lines=lines))
    assert sum(float(line.unit_price) * float(line.quantity) for line in db.get(PosOrder, order['id']).lines) == 220
    with pytest.raises(ValueError, match='price does not match'):
        create_order(db, OrderCreate(register_session_id=session['id'], lines=[{**lines[1], 'unit_price': 70}, lines[0]]))
    db.close()


def test_sold_out_qualifier_is_rejected_before_pricing():
    from app.models.entities import SystemSetting
    db = make_session()
    register = seed_register(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19', shift_name='AM', opening_float=0))
    qualifier = CatalogItem(menu_item_name='Unavailable drink', display_name='Unavailable drink', category_name='Cafe', module_slug='cafe', prep_station='bar', price=50, pricing_tags_json='["qualifier"]', is_active=True, is_available=False)
    target = CatalogItem(menu_item_name='Target', display_name='Target', category_name='Cafe', module_slug='cafe', prep_station='kitchen', price=100, pricing_tags_json='["target"]', conditional_prices_json='[{"rule_id":"combo","price":"80"}]', is_active=True, is_available=True)
    db.add_all([qualifier, target, SystemSetting(key='catalog_sync', value_json=json.dumps({'pricing_rules':[{'id':'combo','qualifier_tag':'qualifier','target_tag':'target'}]}))])
    db.commit()
    lines = [{'catalog_item_id': qualifier.id, 'quantity': 1, 'unit_price': 50}, {'catalog_item_id': target.id, 'quantity': 1, 'unit_price': 80}]
    with pytest.raises(ValueError, match='Unavailable drink is sold out'):
        create_order(db, OrderCreate(register_session_id=session['id'], lines=lines))
    db.rollback()
    assert db.query(PosOrder).count() == 0
    db.close()


def _seed_catalog_availability_session(db):
    register = seed_register(db)
    active = seed_catalog(db)
    register_session = open_register_session(
        db, RegisterSessionOpen(register_id=register.id, business_date='2026-04-19',
                                shift_name='AM', opening_float=0),
    )
    return active, register_session['id']


@pytest.mark.parametrize(('active', 'available', 'override', 'expected'), [
    (True, False, None, 'sold out'),
    (False, True, None, 'inactive'),
    (True, True, False, 'sold out'),
])
def test_checkout_rejects_unavailable_catalog_item_without_persisting_order(
    active, available, override, expected,
):
    db = make_session()
    item, session_id = _seed_catalog_availability_session(db)
    item.is_active = active
    item.is_available = available
    item.availability_override = override
    db.commit()

    with pytest.raises(ValueError, match=expected):
        create_order(db, OrderCreate(register_session_id=session_id, lines=[
            {'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100},
        ]))
    db.rollback()
    assert db.query(PosOrder).count() == 0
    assert db.query(PosOrderLine).count() == 0
    db.close()


def test_checkout_rejects_stale_cart_after_item_sells_out():
    db = make_session()
    item, session_id = _seed_catalog_availability_session(db)
    stale_cart = OrderCreate(register_session_id=session_id, lines=[
        {'catalog_item_id': item.id, 'quantity': 2, 'unit_price': 100},
    ])
    # The item was available when the cashier built the cart.
    assert db.get(CatalogItem, item.id).is_available is True
    item.is_available = False
    db.commit()

    with pytest.raises(ValueError, match='Burger is sold out'):
        create_order(db, stale_cart)
    db.rollback()
    assert db.query(PosOrder).count() == 0
    db.close()


def test_order_edit_rejects_newly_unavailable_item_and_preserves_existing_lines():
    db = make_session()
    item, session_id = _seed_catalog_availability_session(db)
    sold_out = CatalogItem(menu_item_name='Sold out side', display_name='Sold out side',
                           category_name='Meals', module_slug='restaurant', price=20,
                           is_active=True, is_available=False)
    db.add(sold_out)
    db.commit()
    order = create_order(db, OrderCreate(register_session_id=session_id, lines=[
        {'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100},
    ]))
    with pytest.raises(ValueError, match='Sold out side is sold out'):
        update_order(db, order['id'], OrderUpdate(lines=[
            {'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100},
            {'catalog_item_id': sold_out.id, 'quantity': 1, 'unit_price': 20},
        ]))
    db.rollback()
    db.expire_all()
    saved = db.get(PosOrder, order['id'])
    assert saved.status == 'draft'
    assert len(saved.lines) == 1
    assert saved.lines[0].catalog_item_id == item.id
    assert saved.total_amount == 100
    db.close()


def test_existing_order_allows_reduction_or_note_edit_but_not_increased_sold_out_qty():
    db = make_session()
    item, session_id = _seed_catalog_availability_session(db)
    order = create_order(db, OrderCreate(register_session_id=session_id, lines=[
        {'catalog_item_id': item.id, 'quantity': 2, 'unit_price': 100},
    ]))
    item.is_available = False
    db.commit()
    # Operationally, the previously accepted order can still be documented.
    updated = update_order(db, order['id'], OrderUpdate(note='Guest asked for takeaway'))
    assert updated['note'] == 'Guest asked for takeaway'
    assert updated['total_amount'] == 200
    # Existing accepted quantities may be retained/reduced, never increased.
    reduced = update_order(db, order['id'], OrderUpdate(lines=[
        {'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100},
    ]))
    assert reduced['total_amount'] == 100
    with pytest.raises(ValueError, match='Burger is sold out'):
        update_order(db, order['id'], OrderUpdate(lines=[
            {'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100},
            {'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100},
        ]))
    db.rollback()
    db.expire_all()
    assert db.get(PosOrder, order['id']).total_amount == 100
    db.close()


def test_order_edit_enforces_availability_when_catalog_changed_after_cart_prepared():
    from fastapi import HTTPException

    import app.api.orders as orders_api

    db = make_session()
    item, session_id = _seed_catalog_availability_session(db)
    order = create_order(db, OrderCreate(register_session_id=session_id, lines=[
        {'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100},
    ]))
    new_item = CatalogItem(menu_item_name='Soup', display_name='Soup', category_name='Meals',
                           module_slug='restaurant', price=60, is_active=True, is_available=True)
    db.add(new_item)
    db.commit()
    update_payload = OrderUpdate(lines=[
        {'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100},
        {'catalog_item_id': new_item.id, 'quantity': 1, 'unit_price': 60},
    ])
    new_item.is_available = False
    db.commit()

    with pytest.raises(HTTPException) as error:
        orders_api.edit_order(order['id'], update_payload, db=db, user=None)
    assert error.value.status_code == 400
    assert 'sold out' in error.value.detail
    db.expire_all()
    assert len(db.get(PosOrder, order['id']).lines) == 1
    db.close()


def _seed_atomic_checkout_order(db):
    register = seed_register(db)
    item = seed_catalog(db)
    session = open_register_session(db, RegisterSessionOpen(
        register_id=register.id, business_date='2026-04-19', shift_name='AM',
        opening_float=0, opening_note='open',
    ))
    order = create_order(db, OrderCreate(
        register_session_id=session['id'], guest_name='Atomic checkout test',
        lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}],
    ))
    return order


def _assert_atomic_checkout_not_settled(db, order_id):
    db.expire_all()
    order = db.get(PosOrder, order_id)
    assert order.status == 'draft'
    assert not order.payments
    assert db.query(CashMovement).filter(CashMovement.source_order_id == order_id).count() == 0
    assert db.query(SyncOutboxEvent).filter(SyncOutboxEvent.aggregate_type == 'order', SyncOutboxEvent.aggregate_id == order_id).count() == 0
    assert db.query(SyncOutboxEvent).filter(SyncOutboxEvent.event_type == 'cash_movement.created').count() == 0


def test_atomic_checkout_rolls_back_deferred_settlement(monkeypatch):
    db = make_session()
    order = _seed_atomic_checkout_order(db)
    published = []
    monkeypatch.setattr(pos_service, '_publish_kds_refresh', lambda *args, **kwargs: published.append((args, kwargs)))

    staged = pay_order(db, order['id'], OrderPayPayload(payments=[
        OrderPaymentCreate(tender_type='cash', amount_applied=100, amount_received=100),
    ]), commit=False)
    assert staged['status'] == 'paid'
    assert db.query(CashMovement).filter(CashMovement.source_order_id == order['id']).count() == 1
    assert published == []  # A rolled-back sale must never appear on the kitchen display.
    db.rollback()

    _assert_atomic_checkout_not_settled(db, order['id'])
    assert published == []
    db.close()


def _seed_atomic_checkout_cashier(db):
    from app.models.entities import User
    from app.services.auth_service import hash_password

    cashier = User(
        username='atomic-checkout-cashier', full_name='Atomic Checkout Cashier',
        hashed_password=hash_password('synthetic-checkout-password'),
        role='cashier', is_active=True, must_change_password=False,
    )
    db.add(cashier)
    db.commit()
    db.refresh(cashier)
    return cashier


def test_atomic_checkout_rolls_back_if_inventory_enqueue_fails(monkeypatch):
    import app.api.orders as orders_api

    db = make_session()
    order = _seed_atomic_checkout_order(db)
    cashier = _seed_atomic_checkout_cashier(db)
    published = []
    monkeypatch.setattr(pos_service, '_publish_kds_refresh', lambda *args, **kwargs: published.append(True))

    def fail_inventory(*args, **kwargs):
        raise RuntimeError('Injected Inventory event failure')

    monkeypatch.setattr(orders_api, 'enqueue_inventory_event', fail_inventory)
    with pytest.raises(RuntimeError, match='Injected Inventory event failure'):
        orders_api.settle_order(
            order['id'],
            OrderPayPayload(payments=[OrderPaymentCreate(tender_type='cash', amount_applied=100, amount_received=100)]),
            db=db, current_user=cashier,
        )

    _assert_atomic_checkout_not_settled(db, order['id'])
    assert published == []
    db.close()


def test_atomic_checkout_rolls_back_if_operations_enqueue_fails(monkeypatch):
    import app.api.orders as orders_api

    db = make_session()
    order = _seed_atomic_checkout_order(db)
    cashier = _seed_atomic_checkout_cashier(db)

    def fail_operations(*args, **kwargs):
        raise RuntimeError('Injected Operations event failure')

    monkeypatch.setattr(orders_api, 'enqueue_operations_event', fail_operations)
    with pytest.raises(RuntimeError, match='Injected Operations event failure'):
        orders_api.settle_order(
            order['id'],
            OrderPayPayload(payments=[OrderPaymentCreate(tender_type='cash', amount_applied=100, amount_received=100)]),
            db=db, current_user=cashier,
        )

    _assert_atomic_checkout_not_settled(db, order['id'])
    db.close()


def test_atomic_checkout_commits_once_then_notifies_kitchen_and_blocks_replay(monkeypatch):
    from fastapi import HTTPException

    import app.api.orders as orders_api

    db = make_session()
    order = _seed_atomic_checkout_order(db)
    cashier = _seed_atomic_checkout_cashier(db)
    notifications = []
    commits = []
    original_commit = db.commit

    def counted_commit():
        commits.append(True)
        original_commit()

    def kitchen_notify(stations, reason, payload):
        notifications.append((stations, reason, payload, db.get(PosOrder, order['id']).status,
                              db.query(CashMovement).filter(CashMovement.source_order_id == order['id']).count()))

    monkeypatch.setattr(db, 'commit', counted_commit)
    monkeypatch.setattr(pos_service, '_publish_kds_refresh', kitchen_notify)
    monkeypatch.setattr(orders_api.enqueue_operations_event.__globals__['settings'], 'operations_integration_enabled', True)

    payment = OrderPayPayload(payments=[
        OrderPaymentCreate(tender_type='cash', amount_applied=50, amount_received=50),
        OrderPaymentCreate(tender_type='gcash', amount_applied=50, amount_received=50,
                           accounting_financial_account_id=2, reference_no='GC-ATOMIC-1'),
    ])
    result = orders_api.settle_order(order['id'], payment, db=db, current_user=cashier)
    assert result['status'] == 'paid'
    assert len(commits) == 1
    assert len(notifications) == 1
    assert notifications[0][1] == 'ticket_finalized'
    assert notifications[0][3:] == ('paid', 1)
    assert db.query(SyncOutboxEvent).filter(SyncOutboxEvent.event_type == 'inventory.sale_completed').count() == 1
    assert db.query(SyncOutboxEvent).filter(SyncOutboxEvent.event_type == 'operations.v2.order.finalized').count() == 1
    assert db.query(SyncOutboxEvent).filter(SyncOutboxEvent.event_type == 'payment.collected').count() == 1
    with pytest.raises(HTTPException) as blocked:
        orders_api.settle_order(order['id'], payment, db=db, current_user=cashier)
    assert blocked.value.status_code == 400
    assert db.query(CashMovement).filter(CashMovement.source_order_id == order['id']).count() == 1
    assert len(notifications) == 1
    db.close()


def _seed_atomic_void_order(db):
    register = seed_register(db)
    item = seed_catalog(db)
    manager = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(
        register_id=register.id, business_date='2026-04-19', shift_name='AM',
        opening_float=0, opening_note='open',
    ))
    order = create_order(db, OrderCreate(
        register_session_id=session['id'], guest_name='Void atomicity test',
        lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}],
    ))
    pay_order(db, order['id'], OrderPayPayload(payments=[
        OrderPaymentCreate(tender_type='cash', amount_applied=100, amount_received=100),
    ]))
    return order, manager


def _assert_atomic_void_not_applied(db, order_id):
    db.expire_all()
    order = db.get(PosOrder, order_id)
    assert order.status == 'paid'
    assert order.void_reason is None
    assert db.query(CashMovement).filter(
        CashMovement.source_order_id == order_id, CashMovement.movement_type == 'cash_sale',
    ).count() == 1
    assert db.query(CashMovement).filter(
        CashMovement.source_order_id == order_id, CashMovement.movement_type == 'refund',
    ).count() == 0
    assert db.query(SyncOutboxEvent).filter(
        SyncOutboxEvent.event_type == 'order.voided', SyncOutboxEvent.aggregate_id == order_id,
    ).count() == 0
    assert db.query(SyncOutboxEvent).filter(
        SyncOutboxEvent.event_type == 'inventory.sale_voided', SyncOutboxEvent.aggregate_id == order_id,
    ).count() == 0
    assert db.query(ManagerApproval).filter(ManagerApproval.approval_type == 'void').count() == 0


def test_atomic_void_rolls_back_all_cash_refund_movements(monkeypatch):
    db = make_session()
    order, manager = _seed_atomic_void_order(db)
    notifications = []
    monkeypatch.setattr(pos_service, '_publish_kds_refresh', lambda *args, **kwargs: notifications.append(True))

    result = void_order(db, order['id'], 'Wrong order', user_id=manager.id,
                        approved_by_user_id=manager.id, commit=False)
    assert result['status'] == 'voided'
    assert db.query(CashMovement).filter(
        CashMovement.source_order_id == order['id'], CashMovement.movement_type == 'refund',
    ).count() == 1
    assert notifications == []
    db.rollback()
    _assert_atomic_void_not_applied(db, order['id'])
    db.close()


def test_atomic_void_rolls_back_when_inventory_enqueue_fails(monkeypatch):
    import app.api.orders as orders_api

    db = make_session()
    order, manager = _seed_atomic_void_order(db)
    notifications = []
    monkeypatch.setattr(pos_service, '_publish_kds_refresh', lambda *args, **kwargs: notifications.append(True))

    def fail_inventory(*args, **kwargs):
        raise RuntimeError('Injected void Inventory failure')

    monkeypatch.setattr(orders_api, 'enqueue_inventory_event', fail_inventory)
    with pytest.raises(RuntimeError, match='Injected void Inventory failure'):
        orders_api.cancel_order(order['id'], OrderVoidPayload(reason='Wrong order'),
                                db=db, current_user=manager)
    _assert_atomic_void_not_applied(db, order['id'])
    assert notifications == []
    db.close()


def test_atomic_void_rolls_back_when_operations_enqueue_fails(monkeypatch):
    import app.api.orders as orders_api

    db = make_session()
    order, manager = _seed_atomic_void_order(db)

    def fail_operations(*args, **kwargs):
        raise RuntimeError('Injected void Operations failure')

    monkeypatch.setattr(orders_api, 'enqueue_operations_event', fail_operations)
    with pytest.raises(RuntimeError, match='Injected void Operations failure'):
        orders_api.cancel_order(order['id'], OrderVoidPayload(reason='Wrong order'),
                                db=db, current_user=manager)
    _assert_atomic_void_not_applied(db, order['id'])
    db.close()


def test_atomic_void_commits_once_and_notifies_kitchen_after_commit(monkeypatch):
    from fastapi import HTTPException

    import app.api.orders as orders_api

    db = make_session()
    order, manager = _seed_atomic_void_order(db)
    notices = []
    commits = []
    original_commit = db.commit

    def counted_commit():
        commits.append(True)
        original_commit()

    def notify(stations, reason, payload):
        notices.append((reason, payload, db.get(PosOrder, order['id']).status,
                        db.query(CashMovement).filter(
                            CashMovement.source_order_id == order['id'], CashMovement.movement_type == 'refund',
                        ).count()))

    monkeypatch.setattr(db, 'commit', counted_commit)
    monkeypatch.setattr(pos_service, '_publish_kds_refresh', notify)
    monkeypatch.setattr(orders_api.enqueue_operations_event.__globals__['settings'],
                        'operations_integration_enabled', True)
    result = orders_api.cancel_order(order['id'], OrderVoidPayload(reason='Wrong order'),
                                     db=db, current_user=manager)
    assert result['status'] == 'voided'
    assert len(commits) == 1
    assert notices == [('ticket_cancelled', {'order_id': order['id'],
                                               'order_no': result['order_no'], 'status': 'voided'},
                        'voided', 1)]
    assert db.query(SyncOutboxEvent).filter(SyncOutboxEvent.event_type == 'inventory.sale_voided').count() == 1
    assert db.query(SyncOutboxEvent).filter(SyncOutboxEvent.event_type == 'operations.v2.void.review_needed').count() == 1
    assert db.query(ManagerApproval).filter(ManagerApproval.approval_type == 'void',
                                             ManagerApproval.status == 'consumed').count() == 1
    with pytest.raises(HTTPException) as blocked:
        orders_api.cancel_order(order['id'], OrderVoidPayload(reason='Wrong order'),
                                db=db, current_user=manager)
    assert blocked.value.status_code == 400
    assert db.query(CashMovement).filter(CashMovement.source_order_id == order['id'],
                                          CashMovement.movement_type == 'refund').count() == 1
    assert len(notices) == 1
    db.close()


@pytest.mark.parametrize(('discount', 'error'), [
    (Decimal('-0.01'), 'cannot be negative'),
    (Decimal('-0.001'), 'cannot be negative'),
    (Decimal('100.01'), 'cannot exceed the line gross'),
    (Decimal('150'), 'cannot exceed the line gross'),
])
def test_order_fails_on_negative_discount_or_discount_larger_than_gross(discount, error):
    db = make_session()
    item, session_id = _seed_catalog_availability_session(db)
    with pytest.raises(ValueError, match=error):
        create_order(db, OrderCreate(register_session_id=session_id, lines=[
            {'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': discount},
        ]))
    db.rollback()
    assert db.query(PosOrder).count() == 0
    assert db.query(PosOrderLine).count() == 0
    db.close()


def test_order_edit_rejects_excessive_discount_and_rolls_back_original_amount():
    db = make_session()
    item, session_id = _seed_catalog_availability_session(db)
    order = create_order(db, OrderCreate(register_session_id=session_id, lines=[
        {'catalog_item_id': item.id, 'quantity': 2, 'unit_price': 100},
    ]))
    with pytest.raises(ValueError, match='discount cannot exceed'):
        update_order(db, order['id'], OrderUpdate(lines=[
            {'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100,
             'discount_amount': 150},
        ]))
    db.rollback()
    db.expire_all()
    saved = db.get(PosOrder, order['id'])
    assert saved.total_amount == Decimal('200.00')
    assert saved.discount_amount == Decimal('0.00')
    assert len(saved.lines) == 1
    db.close()


@pytest.mark.parametrize(('field', 'invalid'), [
    ('price', Decimal('-0.01')),
    ('tax_rate', Decimal('-0.01')),
    ('tax_rate', Decimal('1.01')),
    ('service_charge_rate', Decimal('-0.01')),
    ('service_charge_rate', Decimal('1.01')),
])
def test_catalog_write_rejects_negative_price_or_invalid_percentage(field, invalid):
    db = make_session()
    payload = dict(menu_item_name='Invalid', display_name='Invalid', price=100,
                   tax_rate=Decimal('0.12'), service_charge_rate=Decimal('0.10'))
    payload[field] = invalid
    with pytest.raises(ValueError, match='price|rate'):
        create_catalog_item(db, CatalogItemCreate(**payload))
    db.rollback()
    assert db.query(CatalogItem).count() == 0

    item = seed_catalog(db)
    with pytest.raises(ValueError, match='price|rate'):
        update_catalog_item(db, item.id, CatalogItemUpdate(**{field: invalid}))
    db.rollback()
    db.expire_all()
    assert db.get(CatalogItem, item.id).price == Decimal('100')
    assert db.get(CatalogItem, item.id).tax_rate == 0
    assert db.get(CatalogItem, item.id).service_charge_rate == 0
    db.close()


@pytest.mark.parametrize(('value', 'label'), [
    (Decimal('NaN'), 'finite'),
    (Decimal('Infinity'), 'finite'),
    (Decimal('-Infinity'), 'finite'),
    ('not-a-number', 'valid finite'),
])
def test_non_finite_or_malformed_amounts_are_rejected_cleanly(value, label):
    with pytest.raises(ValueError, match=label):
        pos_service._validated_money(value, 'Discount')
    with pytest.raises(ValueError, match='fraction'):
        pos_service._validated_rate(value, 'Tax rate')
    with pytest.raises(ValueError, match='finite'):
        pos_service._validated_quantity(value)


def test_discounted_order_tax_and_service_are_based_on_net_amount():
    db = make_session()
    item, session_id = _seed_catalog_availability_session(db)
    manager = seed_manager(db)
    item.tax_rate = Decimal('0.12')
    item.service_charge_rate = Decimal('0.10')
    db.commit()
    order = create_order(db, OrderCreate(
        register_session_id=session_id, approved_by_user_id=manager.id,
        lines=[{'catalog_item_id': item.id, 'quantity': 2, 'unit_price': 100,
                'discount_amount': 20}],
    ), user_id=manager.id)
    assert order['subtotal_amount'] == Decimal('200.00')
    assert order['discount_amount'] == Decimal('20.00')
    assert order['lines'][0]['line_total'] == Decimal('180.00')
    assert order['tax_amount'] == Decimal('21.60')
    assert order['service_charge_amount'] == Decimal('18.00')
    assert order['total_amount'] == Decimal('219.60')
    assert order['balance_due'] == Decimal('219.60')
    db.close()


def test_modifier_cannot_create_negative_unit_price():
    db = make_session()
    item, session_id = _seed_catalog_availability_session(db)
    item.modifier_groups_json = json.dumps([{
        'id': 'extra', 'mode': 'single',
        'options': [{'label': 'Reduction', 'price_delta': -150}],
    }])
    db.commit()
    with pytest.raises(ValueError, match='unit price cannot be negative'):
        create_order(db, OrderCreate(register_session_id=session_id, lines=[
            {'catalog_item_id': item.id, 'quantity': 1, 'unit_price': -50,
             'modifiers': [{'id': 'extra', 'labels': ['Reduction']}]},
        ]))
    db.rollback()
    assert db.query(PosOrder).count() == 0
    db.close()


def test_historical_invalid_catalog_rate_cannot_enter_new_order():
    db = make_session()
    item, session_id = _seed_catalog_availability_session(db)
    # Direct DB mutation simulates an older malformed catalog record.
    item.tax_rate = Decimal('12')
    db.commit()
    with pytest.raises(ValueError, match='tax rate must be a finite fraction'):
        create_order(db, OrderCreate(register_session_id=session_id, lines=[
            {'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100},
        ]))
    db.rollback()
    assert db.query(PosOrder).count() == 0
    db.close()



def test_open_register_rolls_back_if_opening_float_cannot_be_recorded(monkeypatch):
    db = make_session()
    register = seed_register(db)

    def broken_float(*_args, **_kwargs):
        raise RuntimeError('Cash movement write failed')

    monkeypatch.setattr(pos_service, 'create_cash_movement', broken_float)
    with pytest.raises(RuntimeError, match='Cash movement write failed'):
        open_register_session(db, RegisterSessionOpen(
            register_id=register.id, business_date='2026-04-19',
            shift_name='AM', opening_float=500,
        ))
    db.rollback()
    assert db.query(RegisterSession).count() == 0
    assert db.query(CashMovement).count() == 0
    assert db.query(AuditLog).filter(AuditLog.action == 'session.opened').count() == 0
    db.close()


def test_open_register_commits_float_and_expected_cash_together():
    db = make_session()
    register = seed_register(db)
    session = open_register_session(db, RegisterSessionOpen(
        register_id=register.id, business_date='2026-04-19',
        shift_name='AM', opening_float=350,
    ))
    assert session['status'] == 'open'
    assert session['closing_expected_cash'] == Decimal('350.00')
    movements = db.query(CashMovement).all()
    assert len(movements) == 1
    assert movements[0].movement_type == 'opening_float'
    assert movements[0].amount == Decimal('350.00')
    assert db.query(AuditLog).filter(AuditLog.action == 'session.opened').count() == 1
    assert db.query(SyncOutboxEvent).filter(SyncOutboxEvent.event_type == 'cash_movement.created').count() == 1
    db.close()


def test_close_register_rolls_back_when_accounting_outbox_fails(monkeypatch):
    db = make_session()
    register = seed_register(db)
    session = open_register_session(db, RegisterSessionOpen(
        register_id=register.id, business_date='2026-04-19',
        shift_name='AM', opening_float=150,
    ))
    original_create = pos_service.create_outbox_event

    def fail_closed_outbox(*args, **kwargs):
        if kwargs.get('event_type') == 'session.closed':
            raise RuntimeError('Accounting outbox failure')
        return original_create(*args, **kwargs)

    monkeypatch.setattr(pos_service, 'create_outbox_event', fail_closed_outbox)
    with pytest.raises(RuntimeError, match='Accounting outbox failure'):
        close_register_session(db, session['id'], RegisterSessionClose(closing_actual_cash=150))
    db.rollback()
    db.expire_all()
    shift = db.get(RegisterSession, session['id'])
    assert shift.status == 'open'
    assert shift.closing_actual_cash is None
    assert db.query(SyncOutboxEvent).filter(SyncOutboxEvent.event_type == 'session.closed').count() == 0
    db.close()


def test_close_register_rolls_back_if_operations_enqueue_fails(monkeypatch):
    import app.api.sessions as sessions_api

    db = make_session()
    register = seed_register(db)
    session = open_register_session(db, RegisterSessionOpen(
        register_id=register.id, business_date='2026-04-19',
        shift_name='AM', opening_float=100,
    ))

    def fail_operations(*_args, **_kwargs):
        raise RuntimeError('Operations enqueue failed')

    monkeypatch.setattr(sessions_api, 'enqueue_operations_event', fail_operations)
    with pytest.raises(RuntimeError, match='Operations enqueue failed'):
        sessions_api.close_session(
            session['id'], RegisterSessionClose(closing_actual_cash=100),
            db=db, current_user=None,
        )
    db.expire_all()
    shift = db.get(RegisterSession, session['id'])
    assert shift.status == 'open'
    assert shift.closing_actual_cash is None
    assert db.query(AuditLog).filter(AuditLog.action == 'session.closed').count() == 0
    assert db.query(SyncOutboxEvent).filter(SyncOutboxEvent.event_type == 'session.closed').count() == 0
    db.close()


def test_manual_cash_retry_reuses_existing_movement_and_does_not_double_drawer_balance():
    db = make_session()
    register = seed_register(db)
    session = open_register_session(db, RegisterSessionOpen(
        register_id=register.id, business_date='2026-04-19',
        shift_name='AM', opening_float=0,
    ))
    request_id = str(uuid.uuid4())
    payload = CashMovementCreate(
        register_session_id=session['id'], direction='in', movement_type='paid_in',
        amount=75, category='Change Fund', reference_no='CF-123',
        note='Extra change', client_request_id=request_id,
    )
    first = create_cash_movement(db, payload)
    second = create_cash_movement(db, payload)
    assert first['id'] == second['id']
    assert first['cash_event_uuid'] == second['cash_event_uuid']
    assert db.query(CashMovement).count() == 1
    assert db.query(SyncOutboxEvent).filter(SyncOutboxEvent.event_type == 'cash_movement.created').count() == 1
    assert db.get(RegisterSession, session['id']).closing_expected_cash == Decimal('75.00')
    # Retrying an accepted request after closing must not create another entry.
    close_register_session(db, session['id'], RegisterSessionClose(closing_actual_cash=75))
    replay = create_cash_movement(db, payload)
    assert replay['id'] == first['id']
    assert db.query(CashMovement).count() == 1
    db.close()


def test_manual_cash_idempotency_key_cannot_be_reused_for_different_amount():
    db = make_session()
    register = seed_register(db)
    session = open_register_session(db, RegisterSessionOpen(
        register_id=register.id, business_date='2026-04-19',
        shift_name='AM', opening_float=0,
    ))
    key = str(uuid.uuid4())
    first = CashMovementCreate(register_session_id=session['id'], direction='in',
                               movement_type='paid_in', amount=100,
                               client_request_id=key)
    create_cash_movement(db, first)
    with pytest.raises(ValueError, match='already used'):
        create_cash_movement(db, CashMovementCreate(
            register_session_id=session['id'], direction='in',
            movement_type='paid_in', amount=200, client_request_id=key,
        ))
    db.rollback()
    assert db.query(CashMovement).count() == 1
    db.close()


@pytest.mark.parametrize('request_id', ['not-a-uuid', str(uuid.uuid5(uuid.NAMESPACE_DNS, 'cash-test'))])
def test_manual_cash_idempotency_rejects_malformed_request_id(request_id):
    db = make_session()
    register = seed_register(db)
    session = open_register_session(db, RegisterSessionOpen(
        register_id=register.id, business_date='2026-04-19',
        shift_name='AM', opening_float=0,
    ))
    with pytest.raises(ValueError, match='UUIDv4'):
        create_cash_movement(db, CashMovementCreate(
            register_session_id=session['id'], direction='in',
            movement_type='paid_in', amount=10, client_request_id=request_id,
        ))
    db.rollback()
    assert db.query(CashMovement).count() == 0
    db.close()


def test_cash_api_rolls_back_cash_and_audit_if_operations_enqueue_fails(monkeypatch):
    import app.api.cash as cash_api

    db = make_session()
    register = seed_register(db)
    user = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(
        register_id=register.id, business_date='2026-04-19',
        shift_name='AM', opening_float=0,
    ))

    def fail_operations(*_args, **_kwargs):
        raise RuntimeError('Operations enqueue failed')

    monkeypatch.setattr(cash_api, 'enqueue_operations_event', fail_operations)
    with pytest.raises(RuntimeError, match='Operations enqueue failed'):
        cash_api.add_cash_movement(
            CashMovementCreate(
                register_session_id=session['id'], direction='in',
                movement_type='paid_in', amount=25,
                category='Change Fund', client_request_id=str(uuid.uuid4()),
            ),
            db=db, current_user=user,
        )
    db.expire_all()
    assert db.query(CashMovement).count() == 0
    assert db.get(RegisterSession, session['id']).closing_expected_cash == Decimal('0.00')
    assert db.query(AuditLog).filter(AuditLog.action == 'cash_movement.created').count() == 0
    db.close()


def test_manual_cash_api_forbids_forged_system_sale_and_validates_transfer_direction():
    from fastapi import HTTPException

    import app.api.cash as cash_api

    db = make_session()
    register = seed_register(db)
    user = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(
        register_id=register.id, business_date='2026-04-19',
        shift_name='AM', opening_float=0,
    ))
    with pytest.raises(HTTPException, match='not available for manual entry'):
        cash_api.add_cash_movement(CashMovementCreate(
            register_session_id=session['id'], direction='in',
            movement_type='cash_sale', amount=50,
        ), db=db, current_user=user)
    with pytest.raises(HTTPException, match='direction out'):
        cash_api.add_cash_movement(CashMovementCreate(
            register_session_id=session['id'], direction='in',
            movement_type='bank_deposit', amount=50, note='Bank run',
            reference_no='BANK-123',
        ), db=db, current_user=user)
    assert db.query(CashMovement).count() == 0
    db.close()


def test_manual_cash_api_accepts_manager_authorized_paid_out_without_client_approver_id():
    import app.api.cash as cash_api

    db = make_session()
    register = seed_register(db)
    manager = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(
        register_id=register.id, business_date='2026-04-19',
        shift_name='AM', opening_float=100,
    ))
    movement = cash_api.add_cash_movement(
        CashMovementCreate(
            register_session_id=session['id'], direction='out',
            movement_type='paid_out', amount=25, category='Supplies',
            note='Urgent supplies', reference_no='SUP-1',
            client_request_id=str(uuid.uuid4()),
        ), db=db, current_user=manager,
    )
    assert movement['movement_type'] == 'paid_out'
    assert db.query(CashMovement).count() == 2
    assert db.get(RegisterSession, session['id']).closing_expected_cash == Decimal('75.00')
    assert db.query(AuditLog).filter(AuditLog.action == 'cash_movement.created').count() == 2
    db.close()


def test_authorized_cash_retry_does_not_replace_original_financial_audit_grant():
    import app.api.cash as cash_api

    db = make_session()
    register = seed_register(db)
    manager = seed_manager(db)
    session = open_register_session(db, RegisterSessionOpen(
        register_id=register.id, business_date='2026-04-19',
        shift_name='AM', opening_float=100,
    ))
    key = str(uuid.uuid4())

    def request():
        return CashMovementCreate(
            register_session_id=session['id'], direction='out',
            movement_type='paid_out', amount=15, category='Supplies',
            note='Urgent supplies', reference_no='SUP-RETRY',
            client_request_id=key,
        )

    first = cash_api.add_cash_movement(request(), db=db, current_user=manager)
    audit = db.query(AuditLog).filter(
        AuditLog.action == 'cash_movement.created',
        AuditLog.entity_id == str(first['id']),
    ).one()
    original_details = audit.details_json
    assert 'approval_grant_uuid' in original_details

    again = cash_api.add_cash_movement(request(), db=db, current_user=manager)
    assert again['id'] == first['id']
    db.expire_all()
    recorded_audit = db.query(AuditLog).filter(
        AuditLog.action == 'cash_movement.created',
        AuditLog.entity_id == str(first['id']),
    ).one()
    assert recorded_audit.details_json == original_details
    assert db.query(CashMovement).count() == 2  # Opening float and paid out.
    assert db.get(RegisterSession, session['id']).closing_expected_cash == Decimal('85.00')
    db.close()
