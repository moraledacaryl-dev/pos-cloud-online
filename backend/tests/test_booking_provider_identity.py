"""Actual calendar consumer persists only native mirrored identity, fictional HTTP."""
import asyncio
import copy
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.database import Base
from app.models.entities import InHouseBookingSnapshot, RoomChargePosting, SyncOutboxEvent
from app.schemas.common import (
    InHouseBookingSnapshotCreate,
    InHouseBookingSnapshotUpdate,
    OrderCreate,
    OrderPaymentCreate,
    OrderPayPayload,
    RegisterSessionOpen,
)
from app.services import booking_provider_identity as identity
from app.services import sync_service
from app.services.pos_service import (
    create_in_house_booking_snapshot,
    create_order,
    open_register_session,
    pay_order,
    save_setting_json,
    update_in_house_booking_snapshot,
)
from tests.test_phase7_contracts import seed

ARRIVAL = '2026-07-16'
DEPARTURE = '2026-07-18'
PROPERTY = '909001'
BOOKING = '4242001'


@pytest.fixture
def db():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        save_setting_json(session, 'accounting_sync', {
            'api_base': 'https://accounting.example/api',
        }, username='fictional-test')
        yield session
    engine.dispose()


def calendar_row(booking_id=BOOKING, property_id=PROPERTY, local_id=41, now=None):
    now = now or datetime.now(timezone.utc)
    return {'id': local_id, 'external_source': 'beds24', 'external_booking_id': booking_id,
            'room_name': 'FICT-A', 'guest_name': 'Fictional Guest', 'status': 'confirmed',
            'check_in': ARRIVAL, 'check_out': DEPARTURE,
            'provider_identity': {
                'version': 1, 'state': 'mirrored_identity', 'source': 'accounting_beds24_mirror',
                'property_id': property_id, 'booking_id': booking_id, 'accounting_booking_id': local_id,
                'arrival': ARRIVAL, 'departure': DEPARTURE,
                'mirrored_at': (now - timedelta(minutes=1)).isoformat(),
                'retrieved_at': now.isoformat(),
            }}


def synchronize(db, monkeypatch, rows):
    actual_client = httpx.AsyncClient

    async def handler(request):
        assert request.method == 'GET'
        assert request.url.path == '/api/reservations/bookings/calendar'
        return httpx.Response(200, json=rows)

    with monkeypatch.context() as patch:
        patch.setattr(sync_service.httpx, 'AsyncClient',
                      lambda **kwargs: actual_client(transport=httpx.MockTransport(handler), **kwargs))
        result = asyncio.run(sync_service.sync_in_house_bookings_from_accounting(
            db, start_date=ARRIVAL, end_date=DEPARTURE, force=True,
        ))
    assert result['ok']
    return db.scalars(select(InHouseBookingSnapshot).where(
        InHouseBookingSnapshot.stay_date == ARRIVAL,
    ).order_by(InHouseBookingSnapshot.id)).all()


def test_actual_calendar_reader_persists_exact_server_only_binding(db, monkeypatch):
    rows = synchronize(db, monkeypatch, [calendar_row()])
    assert len(rows) == 1
    snapshot = rows[0]
    proof = identity.snapshot_identity(snapshot)
    assert proof['state'] == 'mirrored_identity'
    assert (proof['property_id'], proof['booking_id'], proof['accounting_booking_id']) == (PROPERTY, BOOKING, 41)
    assert snapshot.beds24_booking_id == BOOKING and snapshot.provider_accounting_booking_id == 41
    public = identity.public_snapshot_identity(snapshot)
    assert public['state'] == 'mirrored_identity' and 'property_id' not in public and 'booking_id' not in public
    second = synchronize(db, monkeypatch, [calendar_row()])[0]
    assert second.id == snapshot.id and identity.snapshot_identity(second)['state'] == 'mirrored_identity'


@pytest.mark.parametrize('kind', [
    'no_proof', 'invalid_property', 'wrong_booking', 'wrong_local', 'wrong_source',
    'stale_mirror', 'stale_response', 'future', 'wrong_stay', 'wrong_version',
])
def test_missing_malformed_stale_conflicting_incoming_never_certifies(db, monkeypatch, kind):
    row = calendar_row()
    proof = row['provider_identity']
    if kind == 'no_proof':
        row.pop('provider_identity')
    elif kind == 'invalid_property':
        proof['property_id'] = 'bad'
    elif kind == 'wrong_booking':
        proof['booking_id'] = '4242002'
    elif kind == 'wrong_local':
        proof['accounting_booking_id'] = 99
    elif kind == 'wrong_source':
        row['external_source'] = 'other'
    elif kind == 'stale_mirror':
        proof['mirrored_at'] = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    elif kind == 'stale_response':
        proof.update(mirrored_at=(datetime.now(timezone.utc) - timedelta(minutes=12)).isoformat(),
                     retrieved_at=(datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat())
    elif kind == 'future':
        proof['retrieved_at'] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    elif kind == 'wrong_stay':
        proof['departure'] = '2026-07-19'
    elif kind == 'wrong_version':
        proof['version'] = 2
    snapshot = synchronize(db, monkeypatch, [row])[0]
    result = identity.snapshot_identity(snapshot)
    assert result['state'] == 'unavailable' and 'booking_id' not in result
    assert snapshot.beds24_booking_id == BOOKING
    assert snapshot.provider_accounting_booking_id is None


def test_mixed_property_and_duplicate_identity_are_held(db, monkeypatch):
    first = calendar_row()
    second = calendar_row('4242002', '909002', 42)
    snapshots = synchronize(db, monkeypatch, [first, second])
    assert len(snapshots) == 2
    assert all(identity.snapshot_identity(s)['reason'] == 'mixed_property_scope' for s in snapshots)
    duplicate = copy.deepcopy(first)
    snapshots = synchronize(db, monkeypatch, [first, duplicate])
    active = [s for s in snapshots if s.is_active]
    assert active and all(identity.snapshot_identity(s)['reason'] == 'duplicate_provider_identity' for s in active)


def test_property_change_and_provider_booking_change_preserve_previous_anchor(db, monkeypatch):
    first = synchronize(db, monkeypatch, [calendar_row()])[0]
    old_id = first.id
    changed = synchronize(db, monkeypatch, [calendar_row(property_id='909002')])[0]
    assert changed.id == old_id and identity.snapshot_identity(changed)['reason'] == 'changed_binding'
    repeated = synchronize(db, monkeypatch, [calendar_row(property_id='909002')])[0]
    assert identity.snapshot_identity(repeated)['reason'] == 'changed_binding'
    changed_booking = synchronize(db, monkeypatch, [calendar_row(booking_id='4242002')])
    active = [s for s in changed_booking if s.is_active]
    assert len(active) == 1 and active[0].beds24_booking_id == '4242002'
    assert identity.snapshot_identity(active[0])['reason'] == 'changed_binding'
    assert first.provider_accounting_booking_id == 41


def test_missing_then_older_mirror_never_replays_as_current(db, monkeypatch):
    now = datetime.now(timezone.utc)
    synchronize(db, monkeypatch, [calendar_row(now=now)])
    missing = calendar_row(now=now)
    missing.pop('provider_identity')
    assert identity.snapshot_identity(synchronize(db, monkeypatch, [missing])[0])['state'] == 'unavailable'
    older = calendar_row(now=now - timedelta(seconds=30))
    assert identity.snapshot_identity(synchronize(db, monkeypatch, [older])[0])['reason'] == 'older_mirror'


def test_local_fallback_and_manual_input_do_not_manufacture_provenance(db, monkeypatch):
    row = calendar_row()
    row.update(external_source=None, external_booking_id=None)
    row.pop('provider_identity')
    local = synchronize(db, monkeypatch, [row])[0]
    assert local.beds24_booking_id == 'accounting:41'
    assert identity.snapshot_identity(local)['reason'] == 'local_fallback'
    fake = create_in_house_booking_snapshot(db, InHouseBookingSnapshotCreate(
        stay_date=ARRIVAL, room_number='FICT-B', beds24_booking_id='123456',
        provider_identity_json=json.dumps(calendar_row()['provider_identity']),
        provider_accounting_booking_id=41,
    ))
    stored = db.get(InHouseBookingSnapshot, fake['id'])
    assert identity.snapshot_identity(stored)['state'] == 'unavailable'
    assert stored.provider_accounting_booking_id is None


def test_manual_edit_revokes_current_proof_and_expiry_is_checked_on_read(db, monkeypatch):
    first = synchronize(db, monkeypatch, [calendar_row()])[0]
    future = datetime.now(timezone.utc) + timedelta(hours=25)
    assert identity.snapshot_identity(first, now=future)['reason'] == 'stale_or_changed_snapshot'
    edited = update_in_house_booking_snapshot(db, first.id, InHouseBookingSnapshotUpdate(notes='Fictional edit'))
    assert edited['provider_identity']['state'] == 'unavailable'
    assert db.get(InHouseBookingSnapshot, first.id).provider_accounting_booking_id == 41
    revived = synchronize(db, monkeypatch, [calendar_row()])[0]
    assert identity.snapshot_identity(revived)['state'] == 'mirrored_identity'


def test_real_payment_cannot_override_canonical_snapshot_reference(db, monkeypatch):
    snapshot = synchronize(db, monkeypatch, [calendar_row()])[0]
    snap_id = snapshot.id
    manager, register, item = seed(db)
    session = open_register_session(db, RegisterSessionOpen(register_id=register.id,
        business_date=ARRIVAL, shift_name='Fictional AM', opening_float=0))
    order = create_order(db, OrderCreate(register_session_id=session['id'],
        guest_name='Fictional Guest', lines=[{'catalog_item_id': item.id, 'quantity': 1, 'unit_price': 100, 'discount_amount': 0}]))
    with pytest.raises(ValueError, match='booking reference changed'):
        pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(
            tender_type='room_charge', amount_applied=100, room_charge_booking_snapshot_id=snap_id,
            room_charge_beds24_booking_id='4242999',
        )]), user_id=manager.id)
    db.rollback()
    result = pay_order(db, order['id'], OrderPayPayload(payments=[OrderPaymentCreate(
        tender_type='room_charge', amount_applied=100, room_charge_booking_snapshot_id=snap_id,
    )]), user_id=manager.id)
    assert result['status'] == 'folio_pending'
    posting = db.scalars(select(RoomChargePosting).where(RoomChargePosting.order_id == order['id'])).one()
    assert posting.beds24_booking_id == BOOKING
    event = db.scalars(select(SyncOutboxEvent).where(
        SyncOutboxEvent.event_type == 'room_charge.request_created')).one()
    payload_before = event.payload_json
    synchronize(db, monkeypatch, [calendar_row()])
    assert db.get(SyncOutboxEvent, event.id).payload_json == payload_before



def test_provenance_migration_preserves_populated_old_snapshot_and_holds_downgrade(tmp_path):
    import os
    import sqlite3
    import subprocess
    import sys
    from pathlib import Path

    path = tmp_path / 'fictional-booking-migration.db'
    env = {**os.environ, 'DATABASE_URL': 'sqlite:///' + str(path)}
    cwd = Path(__file__).resolve().parents[1]

    def migrate(action, rev):
        return subprocess.run([sys.executable, '-m', 'alembic', action, rev], cwd=cwd, env=env,
                              check=False, capture_output=True, text=True)

    result = migrate('upgrade', '0017_breakfast_drink_task')
    assert result.returncode == 0, result.stderr
    with sqlite3.connect(path) as c:
        # 0001 may have used current Base metadata. Model the actual populated
        # pre-change schema by removing only the two newly proposed fields.
        current = {row[1] for row in c.execute('PRAGMA table_info(in_house_booking_snapshots)')}
        if 'provider_identity_json' in current:
            c.execute('DROP INDEX IF EXISTS ix_in_house_booking_snapshots_provider_accounting_booking_id')
            c.execute('ALTER TABLE in_house_booking_snapshots DROP COLUMN provider_identity_json')
            c.execute('ALTER TABLE in_house_booking_snapshots DROP COLUMN provider_accounting_booking_id')
        c.execute("INSERT INTO in_house_booking_snapshots(id,stay_date,room_number,booking_status,source,is_active,beds24_booking_id) "
                  "VALUES(1,'2026-07-16','FICT-A','confirmed','accounting_booking_sync',1,'4242001')")
    result = migrate('upgrade', 'head')
    assert result.returncode == 0, result.stderr
    with sqlite3.connect(path) as c:
        assert c.execute('SELECT stay_date,room_number,beds24_booking_id,provider_identity_json,'
                         'provider_accounting_booking_id FROM in_house_booking_snapshots').fetchone() == (
                             ARRIVAL, 'FICT-A', BOOKING, None, None)
        c.execute("UPDATE in_house_booking_snapshots SET provider_identity_json='{}', provider_accounting_booking_id=41")
    result = migrate('downgrade', '0017_breakfast_drink_task')
    assert result.returncode != 0 and 'Booking provenance exists' in result.stderr
    with sqlite3.connect(path) as c:
        assert c.execute('SELECT provider_accounting_booking_id FROM in_house_booking_snapshots').fetchone() == (41,)
