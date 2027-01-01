"""Actual POS room charge/status/outbox paths; no provider or financial actions."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.database import Base
from app.models.entities import RoomChargePosting, SyncOutboxEvent, User
from app.schemas.common import (
    OrderCreate,
    OrderPaymentCreate,
    OrderPayPayload,
    RefundCreate,
    RegisterSessionOpen,
    RoomChargePostingStatusUpdate,
)
from app.services import booking_provider_identity, sync_service
from app.services import manual_room_posting_assertion as assertion
from app.services.pos_service import (
    _serialize_outbox,
    create_order,
    create_outbox_event,
    create_refund,
    open_register_session,
    pay_order,
    save_setting_json,
    update_room_charge_posting_status,
)
from tests.test_booking_provider_identity import ARRIVAL, calendar_row, synchronize
from tests.test_phase7_contracts import seed


@pytest.fixture
def ctx():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        save_setting_json(db, 'accounting_sync', {'api_base': 'https://accounting.example/api'}, username='fictional')
        manager, register, item = seed(db)
        session = open_register_session(db, RegisterSessionOpen(register_id=register.id,
            business_date=ARRIVAL, shift_name='Fictional AM', opening_float=0))
        yield db, manager, item, session
    engine.dispose()


def charge(ctx, snapshot_id):
    db, manager, item, session = ctx
    order = create_order(db, OrderCreate(register_session_id=session['id'], guest_name='Fictional Guest',
        lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}]))
    pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(
        tender_type='room_charge', amount_applied=100, room_charge_booking_snapshot_id=snapshot_id,
    )]), user_id=manager.id)
    return db.scalars(select(RoomChargePosting).where(RoomChargePosting.order_id == order['id'])).one()


def confirm(ctx, posting, reference='FICT-PMS-55', actor=None):
    db, manager, _, _ = ctx
    return update_room_charge_posting_status(db, posting.id, RoomChargePostingStatusUpdate(
        posting_status='posted_to_beds24', beds24_posting_reference=reference,
    ), user_id=manager.id if actor is None else actor)


def event_for(db, posting):
    return db.scalars(select(SyncOutboxEvent).where(
        SyncOutboxEvent.aggregate_id == posting.id, SyncOutboxEvent.event_type == assertion.EVENT,
    )).first()


def original_for(db, posting):
    return db.scalars(select(SyncOutboxEvent).where(
        SyncOutboxEvent.aggregate_id == posting.id, SyncOutboxEvent.event_type == 'room_charge.request_created',
    )).one()


def test_actual_posting_transition_creates_one_immutable_unverified_receipt(ctx, monkeypatch):
    db, manager, _, _ = ctx
    snapshot = synchronize(db, monkeypatch, [calendar_row()])[0]
    posting = charge(ctx, snapshot.id)
    original = original_for(db, posting)
    original_payload = original.payload_json
    proof = json.loads(original_payload)['original_provider_identity']
    assert proof['accounting_booking_id'] == snapshot.provider_accounting_booking_id
    assert proof['property_id'] and proof['booking_id'] == snapshot.beds24_booking_id
    assert 'original_provider_identity' not in json.loads(_serialize_outbox(original)['payload_json'])
    result = confirm(ctx, posting)
    assert result['posting_status'] == 'posted_to_beds24' and result['manual_assertion_state'] == 'unverified_queued'
    row = event_for(db, posting)
    payload = json.loads(row.payload_json)
    assert payload['event_type'] == assertion.EVENT and payload['version'] == 1
    assert payload['assertion_state'] == 'unverified_manual_reference'
    assert payload['original_external_id'] == 'room-charge:' + posting.posting_uuid
    assert payload['provider_identity']['booking_id'] == snapshot.beds24_booking_id
    assert payload['user_entered_reference'] == 'FICT-PMS-55' and payload['actor_user_id'] == manager.id
    assert payload['gross_centavos'] == 10000 and original.payload_json == original_payload
    assert 'FICT-PMS-55' not in _serialize_outbox(row)['payload_json']
    replay = confirm(ctx, posting)
    assert replay['manual_assertion_state'] == 'unverified_queued'
    assert event_for(db, posting).id == row.id and event_for(db, posting).payload_json == row.payload_json
    with pytest.raises(ValueError, match='immutable'):
        confirm(ctx, posting, 'OTHER-REF')
    db.rollback()
    assert original_for(db, posting).payload_json == original_payload
    with pytest.raises(ValueError, match='evidence changed'):
        create_outbox_event(db, aggregate_type=row.aggregate_type, aggregate_id=row.aggregate_id,
                            event_type=row.event_type, idempotency_key=row.idempotency_key,
                            payload={**payload, 'actor_username': 'Changed'})
    db.rollback()


@pytest.mark.parametrize('kind', ['legacy_snapshot', 'historical_original', 'changed_snapshot', 'stale_snapshot', 'wrong_actor'])
def test_missing_or_changed_evidence_holds_assertion_without_claiming_provider_ack(ctx, monkeypatch, kind):
    db, _, _, _ = ctx
    wire = calendar_row()
    if kind == 'legacy_snapshot':
        wire.pop('provider_identity')
    snapshot = synchronize(db, monkeypatch, [wire])[0]
    posting = charge(ctx, snapshot.id)
    if kind == 'historical_original':
        original = original_for(db, posting)
        data = json.loads(original.payload_json)
        data.pop('original_provider_identity')
        original.payload_json = json.dumps(data)
    elif kind == 'changed_snapshot':
        booking_provider_identity.invalidate(snapshot, 'changed_binding')
    elif kind == 'stale_snapshot':
        stored = json.loads(snapshot.provider_identity_json)
        stored['mirrored_at'] = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
        snapshot.provider_identity_json = json.dumps(stored)
    actor_id = None
    if kind == 'wrong_actor':
        actor = User(username='fictional-login-only', role='staff', full_name='Fictional staff',
            is_active=True, hashed_password='fixture')
        db.add(actor)
        db.flush()
        actor_id = actor.id
    db.commit()
    result = confirm(ctx, posting, actor=actor_id)
    assert result['manual_assertion_state'] == 'held'
    assert event_for(db, posting) is None


def test_competing_manual_reference_and_negative_reversal_never_assert(ctx, monkeypatch):
    db, manager, _, _ = ctx
    snapshot = synchronize(db, monkeypatch, [calendar_row()])[0]
    first, twin = charge(ctx, snapshot.id), charge(ctx, snapshot.id)
    assert confirm(ctx, first)['manual_assertion_state'] == 'unverified_queued'
    assert confirm(ctx, twin, 'fict.pms/55')['manual_assertion_state'] == 'held'
    assert event_for(db, twin) is None
    third = charge(ctx, snapshot.id)
    create_refund(db, third.order_id, RefundCreate(refund_mode='full', reason_text='Fictional cancellation',
        approved_by_user_id=manager.id), cashier_user_id=manager.id)
    assert confirm(ctx, third, 'FICT-PMS-99')['manual_assertion_state'] == 'held'
    negative = db.scalars(select(RoomChargePosting).where(RoomChargePosting.order_id == third.order_id,
        RoomChargePosting.charge_amount < 0)).one()
    assert confirm(ctx, negative, 'FICT-PMS-100')['manual_assertion_state'] == 'held'
    assert event_for(db, negative) is None


def test_actual_outbox_waits_for_original_and_replays_identical_wire(ctx, monkeypatch):
    db, _, _, _ = ctx
    posting = charge(ctx, synchronize(db, monkeypatch, [calendar_row()])[0].id)
    assert confirm(ctx, posting)['manual_assertion_state'] == 'unverified_queued'
    event = event_for(db, posting)
    event_payload = event.payload_json
    assert asyncio.run(sync_service.retry_outbox_event(db, event.id))['skipped']
    original_for(db, posting).status = 'synced'
    db.commit()
    calls = []
    client_type = httpx.AsyncClient

    async def handler(request):
        assert request.method == 'POST'
        assert request.url.path == '/api/integrations/pos-review/room-charge'
        data = json.loads(request.content)
        calls.append(data)
        if len(calls) == 1:
            return httpx.Response(503, json={'error': 'fictional outage'})
        return httpx.Response(200, json={'id': 10, 'status': 'ready_for_review', 'financial_effect': 'reference_only',
            'provider_posting_state': 'unverified',
            'source_event_id': 'pos:room_charge_manual_posting_assertion:' + data['external_id']})

    monkeypatch.setattr(sync_service.httpx, 'AsyncClient',
        lambda **kwargs: client_type(transport=httpx.MockTransport(handler), **kwargs))
    failed = asyncio.run(sync_service.retry_outbox_event(db, event.id))
    assert failed['failed'] and event.status == 'failed'
    success = asyncio.run(sync_service.retry_outbox_event(db, event.id))
    assert success['ok'] and success['synced'] == 1 and event.status == 'synced'
    assert calls == [json.loads(event_payload), json.loads(event_payload)]
    assert event.payload_json == event_payload



@pytest.mark.parametrize('kind', ['changed_snapshot', 'custom_route'])
def test_pending_assertion_holds_before_http_when_identity_or_destination_changes(ctx, monkeypatch, kind):
    db, _, _, _ = ctx
    snapshot = synchronize(db, monkeypatch, [calendar_row()])[0]
    posting = charge(ctx, snapshot.id)
    assert confirm(ctx, posting)['manual_assertion_state'] == 'unverified_queued'
    event = event_for(db, posting)
    original_for(db, posting).status = 'synced'
    if kind == 'changed_snapshot':
        booking_provider_identity.invalidate(snapshot, 'changed_binding')
        db.commit()
    else:
        save_setting_json(db, 'accounting_sync', {'api_base': 'https://accounting.example/api',
            'current_erp_pos_room_charge_path': '/legacy-custom-room-charge'}, username='fictional')
        db.commit()
    real = httpx.AsyncClient

    async def unexpected(_request):
        pytest.fail('Held manual assertion must not be sent')

    monkeypatch.setattr(sync_service.httpx, 'AsyncClient',
        lambda **kwargs: real(transport=httpx.MockTransport(unexpected), **kwargs))
    result = asyncio.run(sync_service.retry_outbox_event(db, event.id))
    assert result['blocked'] and event.status == 'blocked'


@pytest.mark.parametrize('field, value', [
    ('property_id', '9999999'), ('accounting_booking_id', 99999),
    ('booking_id', '9999999'), ('arrival', '2026-07-15'),
    ('departure', '2026-07-19'), ('retrieved_at', '2020-01-01T00:00:00Z'),
])
def test_conflicting_original_native_provenance_never_queues_manual_lead(ctx, monkeypatch, field, value):
    db, _, _, _ = ctx
    posting = charge(ctx, synchronize(db, monkeypatch, [calendar_row()])[0].id)
    original = original_for(db, posting)
    payload = json.loads(original.payload_json)
    payload['original_provider_identity'][field] = value
    original.payload_json = json.dumps(payload)
    db.commit()
    assert confirm(ctx, posting)['manual_assertion_state'] == 'held'
    assert event_for(db, posting) is None


@pytest.mark.parametrize('field, value', [
    ('property_id', '9999999'), ('accounting_booking_id', 99999),
    ('booking_id', '9999999'), ('arrival', '2026-07-15'),
    ('departure', '2026-07-19'), ('retrieved_at', '2020-01-01T00:00:00Z'),
])
def test_original_provenance_conflict_after_queue_blocks_delivery(ctx, monkeypatch, field, value):
    db, _, _, _ = ctx
    posting = charge(ctx, synchronize(db, monkeypatch, [calendar_row()])[0].id)
    assert confirm(ctx, posting)['manual_assertion_state'] == 'unverified_queued'
    event = event_for(db, posting)
    original = original_for(db, posting)
    original.status = 'synced'
    payload = json.loads(original.payload_json)
    payload['original_provider_identity'][field] = value
    original.payload_json = json.dumps(payload)
    db.commit()
    real = httpx.AsyncClient

    async def unexpected(_request):
        pytest.fail('Conflicting original provenance must not be sent')

    monkeypatch.setattr(sync_service.httpx, 'AsyncClient',
        lambda **kwargs: real(transport=httpx.MockTransport(unexpected), **kwargs))
    result = asyncio.run(sync_service.retry_outbox_event(db, event.id))
    assert result['blocked'] and event.status == 'blocked'


def test_same_native_binding_refreshed_after_charge_retains_original_evidence(ctx, monkeypatch):
    db, _, _, _ = ctx
    snapshot = synchronize(db, monkeypatch, [calendar_row()])[0]
    posting = charge(ctx, snapshot.id)
    original = original_for(db, posting)
    initial = json.loads(original.payload_json)['original_provider_identity']
    refreshed = synchronize(db, monkeypatch, [calendar_row()])[0]
    assert refreshed.id == snapshot.id
    assert confirm(ctx, posting)['manual_assertion_state'] == 'unverified_queued'
    payload = json.loads(event_for(db, posting).payload_json)
    assert payload['initial_mirrored_at'] == initial['mirrored_at']
    assert original.payload_json and json.loads(original.payload_json)['original_provider_identity'] == initial

def test_room_charge_original_cannot_be_rewritten_or_retrofitted(ctx, monkeypatch):
    db, _, _, _ = ctx
    posting = charge(ctx, synchronize(db, monkeypatch, [calendar_row()])[0].id)
    row = original_for(db, posting)
    payload = json.loads(row.payload_json)
    key = row.idempotency_key
    def replay(data):
        return create_outbox_event(db, aggregate_type=row.aggregate_type, aggregate_id=row.aggregate_id,
            event_type=row.event_type, idempotency_key=key, payload=data)
    assert replay(payload).id == row.id
    changed = json.loads(row.payload_json)
    changed['original_provider_identity']['property_id'] = '9999999'
    with pytest.raises(ValueError, match='evidence changed'):
        replay(changed)
    db.rollback()
    assert json.loads(original_for(db, posting).payload_json) == payload
    legacy = json.loads(row.payload_json)
    legacy.pop('original_provider_identity')
    row.payload_json = json.dumps(legacy)
    db.commit()
    with pytest.raises(ValueError, match='evidence changed'):
        replay(payload)
    db.rollback()
    assert json.loads(original_for(db, posting).payload_json) == legacy
