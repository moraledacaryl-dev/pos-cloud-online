"""Actual POS movement/outbox to the configured Accounting review adapter."""
import asyncio
import json
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.database import Base
from app.models.entities import CashMovement, Outlet, Register, SyncOutboxEvent, User
from app.schemas.common import CashMovementCreate, RegisterSessionOpen
from app.services.pos_service import create_cash_movement, open_register_session
from app.services.sync_service import _push_transfer

CLIENT_REQUEST = '12345678-1234-4234-8234-123456789012'
DAY = '2026-12-28'


def test_actual_transfer_outbox_has_stable_documentary_wire_and_no_destination_receipt():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        outlet = Outlet(code='FICT', name='Fictional', business_unit='F&B', is_active=True)
        manager = User(username='fictional-manager', full_name='Fictional manager',
                       role='manager', hashed_password='fixture', is_active=True)
        db.add_all([outlet, manager]); db.flush()
        source = Register(outlet_id=outlet.id, code='FICT-SOURCE', name='Source',
                          accounting_financial_account_id=22, is_active=True)
        destination = Register(outlet_id=outlet.id, code='FICT-DEST', name='Destination',
                               accounting_financial_account_id=24, is_active=True)
        db.add_all([source, destination]); db.commit()
        session = open_register_session(db, RegisterSessionOpen(
            register_id=source.id, business_date=DAY, shift_name='AM', opening_float=100))
        body = CashMovementCreate(register_session_id=session['id'], direction='out',
            client_request_id=CLIENT_REQUEST, movement_type='drawer_transfer', amount=Decimal('50.00'),
            reference_no='FICTIONAL-MOVE', note='Fictional drawer handover',
            destination_register_id=destination.id)
        movement = create_cash_movement(db, body, approved_by_user_id=manager.id)
        replay = create_cash_movement(db, body, approved_by_user_id=manager.id)
        assert replay['_was_replay'] and replay['id'] == movement['id']
        with pytest.raises(ValueError, match='different operation'):
            create_cash_movement(db, body.model_copy(update={'amount': Decimal('51.00')}),
                                 approved_by_user_id=manager.id)
        db.rollback()
        row = db.query(SyncOutboxEvent).filter_by(event_type='transfer.created').one()
        payload = json.loads(row.payload_json)
        expected_id = str(uuid5(NAMESPACE_URL, 'hidden-oasis-pos/manual-cash/' + CLIENT_REQUEST))
        assert payload['cash_event_uuid'] == expected_id
        assert (payload['from_account_id'], payload['to_account_id']) == (22, 24)
        assert payload['transfer_date'] == DAY
        captured = []
        class Client:
            async def post(self, url, json):
                captured.append((url, json))
                return object()

        config = {'current_erp_transfers_path': '/integrations/pos-review/transfer'}
        for _ in range(2):
            asyncio.run(_push_transfer(Client(), 'https://accounting.example/api', config, payload))
        assert captured[0] == captured[1]
        url, wire = captured[0]
        assert url == 'https://accounting.example/api/integrations/pos-review/transfer'
        assert wire == {'transfer_date': DAY, 'from_account_id': 22, 'to_account_id': 24,
            'amount': 50.0, 'reference_no': 'FICTIONAL-MOVE', 'notes': 'Fictional drawer handover',
            'status': 'posted', 'auto_post_accounting': False, 'allow_overdraw': True,
            'external_source': 'dedicated_pos_cloud', 'external_id': 'cash-transfer:' + expected_id}
        assert db.query(CashMovement).filter_by(movement_type='drawer_transfer').count() == 1
        assert db.query(CashMovement).filter_by(register_id=destination.id).count() == 0
    engine.dispose()
