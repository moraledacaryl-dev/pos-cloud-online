"""Real POS close, synthetic Accounting review and legacy receipt contracts."""
import asyncio
import json
from copy import deepcopy

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.database import Base
from app.models.entities import Outlet, Register, RegisterSession, SyncOutboxEvent, User
from app.models.staff_identity import PosUserStaffLink, StaffIdentity
from app.schemas.common import RegisterSessionClose, RegisterSessionOpen
from app.services import sync_service as sync
from app.services.pos_service import close_register_session, open_register_session

DAY = '2026-10-08'
BASE = 'https://fixture.invalid'
REVIEW = '/integrations/pos-review/reconciliation'
CONFIG = dict(api_base=BASE, current_erp_reconciliation_path=REVIEW,
              current_erp_reconciliations_lookup_path='/reconciliations')


def receipt(sent):
    code, day, amount = sent['shift_name'], sent['reconciliation_date'], sent['actual_counted']
    key = 'pos:register_reconciliation:' + code
    links = dict(target_type='pos_register_reconciliation', target_id=f'{day}:{code}',
                 transaction_date=day, shift_name=code, actual_counted=amount, status='counted')
    return dict(id=31, source_app='pos', source_entity_type='register_reconciliation', source_revision=1,
                source_event_id=key, idempotency_key=key, proposed_account_id=sent['financial_account_id'],
                amount=amount, currency='PHP', financial_effect='reference_only', status='ready_for_review',
                reviewed_at=None, reviewed_by=None, proposed_links=links, payload=deepcopy(sent),
                accepted_transaction_id=None, accepted_journal_entry_id=None, accepted_receivable_id=None,
                accepted_payable_id=None, rejection_reason=None,
                validation={'valid': True, 'errors': []})


class Accounting:
    def __init__(self):
        self.posts = []
        self.rows = []
        self.review = None
        self.status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def get(self, url, params):
        assert url == BASE + '/reconciliations'
        return httpx.Response(200, json=self.rows)

    async def post(self, url, json, *, follow_redirects=None):
        self.posts.append(deepcopy(json))
        if url == BASE + REVIEW + '/v2':
            assert follow_redirects is False
            if self.review is None:
                self.review = receipt(json)
                identity = json['close_identity']
                self.review['idempotency_key'] = 'pos:register_close_uuid:' + identity['event_uuid']
                self.review['register_close_receipt'] = dict(
                    version=2, pos_event_uuid=identity['event_uuid'], closer_staff_id=identity['closer_staff_id'],
                    source_event_id=self.review['source_event_id'], review_state='ready_for_review',
                    cash_posting='unverified', currency_at_intake='PHP', reviewer_staff_id=None,
                    independent_review='unavailable', owner_review_recorded=None)
            return httpx.Response(self.status, json=self.review)
        if url == BASE + REVIEW:
            # A replay can return the original review even when evidence differs.
            if self.review is None:
                self.review = receipt(json)
            return httpx.Response(self.status, json=self.review)
        assert url == BASE + '/reconciliations'
        self.rows.append(dict(id=9, **json))
        return httpx.Response(200, json=self.rows[-1])


@pytest.fixture
def shift(monkeypatch):
    yield from make_shift(monkeypatch)


def link(db):
    db.add(StaffIdentity(id=22, is_active=True, source_staff_id=701, employee_code='FX1', display_name='Fixture',
                         last_external_id='import-1', last_synced_at_text='2026-10-08T01:00:00Z'))
    db.flush()
    db.add(PosUserStaffLink(user_id=3, staff_identity_id=22))
    db.commit()


def make_shift(monkeypatch, *, strict=False, linked=False):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([User(id=3, username='fixture-till', hashed_password='unused', role='cashier'),
                    Outlet(id=1, code='F', name='Fixture'),
                    Register(id=1, outlet_id=1, name='Fixture till', code='FX', accounting_financial_account_id=42)])
        db.commit()
        if strict:
            monkeypatch.setenv('POS_REGISTER_CLOSE_V2_ENABLED', 'true')
        if linked:
            link(db)
        opened = open_register_session(db, RegisterSessionOpen(register_id=1, business_date=DAY, shift_name='Day'), user_id=3)
        close_register_session(db, opened['id'], RegisterSessionClose(
            closing_actual_cash='25.50', denomination_lines=[dict(line_label='Coins', amount='25.50')]), user_id=3)
        event = db.query(SyncOutboxEvent).filter_by(event_type='session.closed.v2' if strict else 'session.closed').one()
        client = Accounting()
        monkeypatch.setattr(sync, 'get_sync_config', lambda db: CONFIG)
        monkeypatch.setattr(sync.httpx, 'AsyncClient', lambda **kwargs: client)
        yield db, event, client
    engine.dispose()


def test_worker_and_retry_only_confirm_delivery(shift):
    db, event, client = shift
    client.status = 503
    assert asyncio.run(sync.run_outbox_sync(db))['failed'] == 1
    assert event.status == 'failed' and event.synced_at is None
    client.status = 200
    assert asyncio.run(sync.retry_outbox_event(db, event.id))['synced'] == 1
    assert event.status == 'synced' and client.posts[0] == client.posts[1]
    assert client.posts[0]['status'] == 'counted' and 'approved_by' not in client.posts[0]
    assert client.review['status'] == 'ready_for_review'
    with pytest.raises(ValueError, match='already synced'):
        asyncio.run(sync.retry_outbox_event(db, event.id))
    assert db.query(SyncOutboxEvent).count() == 1 and len(client.posts) == 2


def test_old_count_cannot_stand_in_for_review_or_reclose(shift):
    db, event, client = shift
    original = event.payload_json
    client.rows = [{'shift_name': json.loads(original)['session_code']}]
    assert asyncio.run(sync.run_outbox_sync(db))['synced'] == 1
    assert len(client.posts) == 1
    # Simulate an already authorized reopen, without granting any permissions.
    session = db.get(RegisterSession, event.aggregate_id)
    session.status = 'open'
    db.commit()
    close_register_session(db, session.id, RegisterSessionClose(closing_actual_cash=30), user_id=3)
    assert event.payload_json == original and event.status == 'blocked'
    assert asyncio.run(sync.retry_outbox_event(db, event.id))['blocked']
    assert len(client.posts) == 1 and session.closing_actual_cash == 30


@pytest.mark.parametrize('field,value', [
    ('status', 'rejected'), ('status', 'validation_failed'), ('status', 'accepted'),
    ('source_event_id', 'wrong'), ('source_revision', True), ('financial_effect', 'cash_in'),
    ('currency', 'USD'), ('proposed_account_id', 99), ('amount', 25.501), ('amount', None),
    ('proposed_links.transaction_date', '2026-10-07'), ('payload.notes', 'changed'),
    ('validation.valid', False), ('payload.lines', []), ('accepted_transaction_id', 51),
])
def test_conflicting_review_stays_blocked(shift, field, value):
    db, event, client = shift
    client.status = 503
    asyncio.run(sync.run_outbox_sync(db))
    client.status = 200
    parent, _, key = field.rpartition('.')
    (client.review[parent] if parent else client.review)[key] = value
    result = asyncio.run(sync.retry_outbox_event(db, event.id))
    assert result['blocked'] and event.status == 'blocked' and not event.synced_at
    assert 'changed' not in event.last_error


def test_independent_reference_review_replay(shift):
    db, event, client = shift
    client.status = 503
    asyncio.run(sync.run_outbox_sync(db))
    row = client.review
    row.update(status='accepted', reviewed_at='2026-10-09T05:00:00Z', reviewed_by='fictional-owner')
    row['validation'].update(result='reference_linked', target_type='pos_register_reconciliation',
                             target_id=row['proposed_links']['target_id'])
    client.status = 200
    assert asyncio.run(sync.retry_outbox_event(db, event.id))['synced'] == 1
    assert client.posts[0] == client.posts[1]


def test_legacy_duplicate_must_match_even_on_same_shift(shift):
    _, event, client = shift
    payload = json.loads(event.payload_json)

    def push():
        return asyncio.run(sync._push_reconciliation(client, BASE, {}, payload))

    assert push().status_code == 200
    assert push() is None
    original = client.rows[0]
    for changes in [dict(financial_account_id=12), dict(actual_counted=None), dict(actual_counted=26),
                    dict(status='reversed'), dict(lines=[]), dict(reconciliation_date='2026-10-09')]:
        client.rows = [{**original, **changes}]
        with pytest.raises(ValueError):
            push()
    for client.rows in [[original, original], [{}], [dict(shift_name='other')] * 200]:
        with pytest.raises(ValueError):
            push()
    assert len(client.posts) == 1


def test_explicit_zero_is_distinct_from_partial_or_unknown(shift):
    _, event, client = shift
    payload = dict(json.loads(event.payload_json), closing_actual_cash=0, variance_amount=0, denomination_lines=[])
    for changes in [dict(closing_actual_cash=None), dict(variance_amount=False), dict(closing_expected_cash=None),
                    dict(variance_amount=1), dict(currency='USD'), dict(denomination_lines=None),
                    dict(denomination_lines=[dict(line_label='Cash', amount=1, sort_order=0)])]:
        with pytest.raises(ValueError):
            asyncio.run(sync._push_reconciliation(client, BASE, CONFIG, {**payload, **changes}))
    assert not client.posts
    asyncio.run(sync._push_reconciliation(client, BASE, CONFIG, payload))
    assert client.posts[0]['lines'][0]['amount'] == 0


def test_shift_reopened_while_accounting_reply_in_flight(shift):
    db, event, client = shift
    send = client.post

    async def while_sending(url, json):
        response = await send(url, json)
        db.get(RegisterSession, event.aggregate_id).status = 'open'
        db.flush()
        return response

    client.post = while_sending
    assert asyncio.run(sync.run_outbox_sync(db))['blocked'] == 1
    assert event.status == 'blocked' and not event.synced_at
    assert asyncio.run(sync.retry_outbox_event(db, event.id))['blocked']
    assert len(client.posts) == 1


@pytest.fixture
def strict_shift(monkeypatch):
    yield from make_shift(monkeypatch, strict=True, linked=True)


def test_strict_close_exact_replay(strict_shift):
    db, event, client = strict_shift
    client.status = 503
    assert asyncio.run(sync.run_outbox_sync(db))['failed'] == 1
    client.status = 200
    assert asyncio.run(sync.retry_outbox_event(db, event.id))['synced'] == 1
    assert client.posts[0] == client.posts[1]
    assert client.posts[0]['close_identity'] == dict(version=2, closer_staff_id=701, event_uuid=event.event_uuid)
    assert client.posts[0]['currency'] == 'PHP'
    assert sync._serialize_outbox_event(event)['payload_json'] == '{}'


def test_legacy_never_enriched(shift, monkeypatch):
    db, event, client = shift
    link(db)
    monkeypatch.setenv('POS_REGISTER_CLOSE_V2_ENABLED', 'true')
    assert asyncio.run(sync.run_outbox_sync(db))['synced'] == 1
    assert 'close_identity' not in client.posts[0]


def test_no_posthoc_link(monkeypatch):
    for db, event, client in make_shift(monkeypatch, strict=True):
        link(db)
        assert asyncio.run(sync.run_outbox_sync(db))['blocked'] == 1
        assert client.posts == []


@pytest.mark.parametrize('change', ['disabled', 'legacy', 'uuid', 'missing', 'staff', 'inactive', 'source'])
def test_strict_no_downgrade(strict_shift, monkeypatch, change):
    db, event, client = strict_shift
    if change == 'disabled':
        monkeypatch.delenv('POS_REGISTER_CLOSE_V2_ENABLED')
    elif change == 'legacy':
        monkeypatch.setitem(CONFIG, 'current_erp_reconciliation_path', '/reconciliations')
    elif change == 'uuid':
        event.event_uuid = '4084d25f-1742-482a-804c-bb811bc43015'
    elif change == 'missing':
        payload = json.loads(event.payload_json)
        del payload['close_identity']
        event.payload_json = json.dumps(payload)
    elif change == 'staff':
        db.get(StaffIdentity, 22).source_staff_id = 702
    elif change == 'inactive':
        db.get(User, 3).is_active = False
    else:
        db.get(StaffIdentity, 22).last_external_id = None
    db.commit()
    assert asyncio.run(sync.run_outbox_sync(db))['blocked'] == 1
    assert client.posts == []


@pytest.mark.parametrize('change', [{'closer_staff_id': 702}, {'pos_event_uuid': None}, {'reviewer_staff_id': 701},
                                    {'owner_review_recorded': True}, {'version': 1}])
def test_strict_refuses_wrong_ack(strict_shift, change):
    db, event, client = strict_shift
    client.status = 503
    assert asyncio.run(sync.run_outbox_sync(db))['failed'] == 1
    client.status = 200
    client.review['register_close_receipt'].update(change)
    assert asyncio.run(sync.retry_outbox_event(db, event.id))['blocked'] == 1
    assert not event.synced_at


def test_strict_recheck_before_ack(strict_shift):
    db, event, client = strict_shift
    send = client.post

    async def while_sending(*args, **kwargs):
        result = await send(*args, **kwargs)
        db.get(StaffIdentity, 22).is_active = False
        db.flush()
        return result

    client.post = while_sending
    assert asyncio.run(sync.run_outbox_sync(db))['blocked'] == 1
    assert len(client.posts) == 1 and not event.synced_at


@pytest.mark.parametrize('change,allowed', [
    ({}, True), ({'reviewer_staff_id': 701}, False), ({'reviewer_staff_id': True}, False),
    ({'independent_review': 'unavailable'}, False), ({'owner_review_recorded': False}, False),
    ({'cash_posting': 'posted'}, False), ({'review_state': 'ready_for_review'}, False),
])
def test_strict_independently_reviewed_retry(strict_shift, change, allowed):
    db, event, client = strict_shift
    client.status = 503
    assert asyncio.run(sync.run_outbox_sync(db))['failed'] == 1
    row = client.review
    row.update(status='accepted', reviewed_at='2026-10-09T05:00:00Z', reviewed_by='fictional-owner')
    row['validation'].update(result='reference_linked', target_type='pos_register_reconciliation',
                             target_id=row['proposed_links']['target_id'])
    row['register_close_receipt'].update(review_state='accepted', independent_review='verified',
                                         reviewer_staff_id=702, owner_review_recorded=True)
    row['register_close_receipt'].update(change)
    client.status = 200
    result = asyncio.run(sync.retry_outbox_event(db, event.id))
    assert result['synced' if allowed else 'blocked'] == 1
    assert bool(event.synced_at) == allowed
