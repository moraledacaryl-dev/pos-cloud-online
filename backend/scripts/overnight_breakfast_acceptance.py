"""Opt-in R07/R08 acceptance. From POS backend with both test environments installed:

python scripts/overnight_breakfast_acceptance.py /path/to/accounting/backend /path/to/accounting-venv/bin/python

Run only against trusted local sources. Each app gets its own interpreter, in-memory
database and fictional users. Only breakfast service calls cross loopback. The
signed-in principal is injected in TestClient, never supplied by a browser.
"""
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from threading import Thread

import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

DAY = '2030-01-01'
LANE = '/api/reception-breakfast'
BREAKFAST = '/api/breakfast'


class Clock(datetime):
    # 23:59 and 06:30 in Manila, both on the same UTC date.
    instant = datetime(2029, 12, 31, 15, 59, tzinfo=UTC)

    @classmethod
    def now(cls, tz=None):
        return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)

    @classmethod
    def morning(cls):
        cls.instant = datetime(2029, 12, 31, 22, 30, tzinfo=UTC)


@contextmanager
def fixture():
    from app.api import api_router, deps
    from app.db.database import Base, get_db
    from app.models.entities import User

    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(api_router, prefix='/api')
    with Session(engine) as db, TestClient(app) as client:
        app.dependency_overrides[get_db] = lambda: db

        def sign_in(user_id):
            user = db.get(User, user_id)
            assert user.is_active and not user.must_change_password
            app.dependency_overrides[deps.get_current_user] = lambda: user
            client.headers['X-Planning-Operator'] = str(user_id)
            client.headers['X-POS-Operator'] = f'{user_id}.{user.session_version}'

        yield db, client, sign_in, app
    engine.dispose()


@contextmanager
def service(app):
    # Keep the test principal strictly in-process. The real service endpoints
    # still authenticate both directions using a disposable per-run key.
    async def only_service(scope, receive, send):
        if scope['type'] == 'http' and scope['path'].startswith(BREAKFAST + '/service/'):
            return await app(scope, receive, send)
        await send({'type': 'http.response.start', 'status': 404, 'headers': []})
        await send({'type': 'http.response.body', 'body': b''})

    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        server = uvicorn.Server(uvicorn.Config(only_service, lifespan='off', ws='none', log_level='error'))
        thread = Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError('Fixture service did not start')
                time.sleep(.01)
            yield f'http://127.0.0.1:{sock.getsockname()[1]}'
        finally:
            server.should_exit = True
            thread.join(timeout=5)


def ok(response):
    assert response.is_success, (response.request.url.path, response.status_code, response.text)
    return response.json()


def accounting():
    from app.core import business_clock
    from app.models import entities as m

    business_clock.datetime = Clock
    assert business_clock.business_today() == '2029-12-31'
    os.environ.update(ACCOUNTING_BREAKFAST_PRESELECTION_ENABLED='true',
                      ACCOUNTING_BREAKFAST_STAFF_PLANNING_ENABLED='true',
                      ACCOUNTING_BREAKFAST_SECURITY_USER_IDS='102')
    with fixture() as (db, client, sign_in, app):
        db.add_all([m.User(id=101, username='fixture-confirm', role='owner', hashed_password='unused'),
                    m.User(id=102, username='fixture-security', role='staff', hashed_password='unused'),
                    m.Booking(id=7, guest_name='Fixture guest', room_name='Fixture room', status='checked_in',
                              check_in='2029-12-31', check_out=DAY, breakfast_included=1)])
        db.commit()
        sign_in(101)
        allowance = f'{BREAKFAST}/allowances/7/{DAY}'
        confirm = dict(confirmed=True, included_count=1)
        assert ok(client.put(allowance, json=confirm))['confirmed']
        sign_in(102)
        assert client.put(allowance, json=confirm).status_code == 403
        plan = f'{BREAKFAST}/staff-planning/7/{DAY}'
        menu = ok(client.get(plan))['catalog']
        assert menu['meals'] == [{'catalog_item_id': 6, 'name': 'Fixture rice'}]
        choice = dict(guest_slot=1, expected_revision=0, catalog_item_id=6,
                      drink_choice='brewed_coffee', note='No salt')
        assert ok(client.put(plan, json=choice))['revision'] == 1
        edit = dict(choice, expected_revision=1, drink_choice='sikwate')
        for _ in range(2):
            assert ok(client.put(plan, json=edit))['revision'] == 2
        assert client.put(plan, json=choice).status_code == 409
        audit = db.query(m.AuditEvent).filter_by(entity_type='breakfast_plan_slot').order_by(m.AuditEvent.id).all()
        assert [(r.user_id, r.username, r.action) for r in audit] == [
            (102, 'fixture-security', 'created'), (102, 'fixture-security', 'updated')]
        assert all(r.created_at for r in audit) and len({r.correlation_id for r in audit}) == 2
        first, latest = [json.loads(r.after_json) for r in audit]
        assert first == json.loads(audit[1].before_json)
        assert (first['revision'], first['drink_choice']) == (1, 'brewed_coffee')
        assert (latest['revision'], latest['drink_choice']) == (2, 'sikwate')
        assert db.query(m.BreakfastReservation).count() == db.query(m.BreakfastGuestSlot).count() == 0
        assert client.get(BREAKFAST + '/service/allowances/' + DAY).status_code == 401
        Clock.morning()
        assert business_clock.business_today() == DAY
        with service(app) as url:
            print(url, flush=True)
            ticket = sys.stdin.readline().strip()
            if not ticket:
                return
        db.expire_all()
        assert ok(client.get(plan))['plans'][0]['status'] == 'ticketed'
        assert client.put(plan, json=dict(choice, expected_revision=2)).status_code == 409
        rows = db.query(m.BreakfastReservation).all()
        assert sorted(r.actor_id for r in rows) == [202, 203] and all(r.pos_order_uuid for r in rows)
        slot = db.query(m.BreakfastPlanSlot).one()
        assert (slot.revision, slot.updated_by) == (2, 'fixture-security')
        linked = db.get(m.BreakfastReservation, slot.reservation_id)
        assert linked.actor_id == 202 and linked.pos_order_no == ticket
        assert db.query(m.AuditEvent).filter_by(entity_type='breakfast_plan_slot').count() == 2
        assert db.query(m.BreakfastGuestSlot).count() == 2
        for model in (m.MoneyTransaction, m.JournalEntry, m.BookingFolioLine, m.StockMovement):
            assert db.query(model).count() == 0


def pos():
    from app.models import entities as m
    from app.models.staff_identity import PosUserStaffLink, StaffIdentity
    from app.services import breakfast_orders, pos_service

    pos_service.datetime = Clock
    assert pos_service.today_iso() == '2029-12-31'
    os.environ.update(POS_BREAKFAST_PRESELECTION_ENABLED='true', POS_BREAKFAST_DRINK_STATION='cafe',
                      POS_RECEPTION_BREAKFAST_ENABLED='true', POS_RECEPTION_BREAKFAST_USER_IDS='[202]',
                      POS_RECEPTION_BREAKFAST_REGISTER_ID='4', POS_KDS_STATION_SCOPE_ENABLED='true',
                      POS_KDS_STATION_SCOPE_JSON=json.dumps([
                          dict(pos_user_id=205, source_staff_id=705, stations=['kitchen']),
                          dict(pos_user_id=206, source_staff_id=706, stations=['cafe'])]))
    with fixture() as (db, client, sign_in, app):
        for uid, name, role in [(201, 'security', 'staff'), (202, 'reception', 'staff'),
                                (203, 'cashier', 'cashier'), (204, 'owner', 'owner'),
                                (205, 'cook', 'kitchen'), (206, 'barista', 'barista')]:
            db.add(m.User(id=uid, username='fixture-' + name, role=role, hashed_password='unused'))
            db.add(StaffIdentity(id=uid, source_staff_id=uid + 500, employee_code=f'FIX-{uid}',
                                 display_name='Fixture ' + name, is_active=True))
            db.add(PosUserStaffLink(user_id=uid, staff_identity_id=uid))
        db.add_all([m.Outlet(id=1, code='F', name='Fixture'),
                    m.Register(id=4, outlet_id=1, code='F4', name='Fixture till', accounting_financial_account_id=1),
                    m.CatalogItem(id=6, menu_item_name='Rice', display_name='Fixture rice', category_name='Breakfast',
                                  prep_station='kitchen', price=150, sku_code='FX-RICE'),
                    m.CatalogItem(id=8, menu_item_name='Juice', display_name='Juice', category_name='Drinks',
                                  prep_station='bar', price=90, sku_code='FX-JUICE')])
        db.commit()
        with service(app) as url:
            env = dict(os.environ, ACCOUNTING_BREAKFAST_POS_CATALOG_URL=url)
            # POS validates both service settings even for its catalog GET.
            os.environ['ACCOUNTING_POS_BREAKFAST_URL'] = url
            assert client.get(BREAKFAST + '/service/planning-catalog').status_code == 401
            with subprocess.Popen([sys.argv[2], '-I', '-B', __file__, '--accounting', sys.argv[1]],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env) as peer:
                remote = peer.stdout.readline().strip()
                assert remote.startswith('http://127.0.0.1:'), remote
                os.environ['ACCOUNTING_POS_BREAKFAST_URL'] = remote
                Clock.morning()
                assert pos_service.today_iso() == DAY
                db.add(m.RegisterSession(id=5, register_id=4, session_code='F5', opened_by_user_id=203,
                                         shift_name='Early', status='open', business_date=DAY))
                db.commit()
                ticket = morning(db, client, sign_in, m, breakfast_orders)
                peer.stdin.write(ticket + '\n')
                peer.stdin.flush()
                assert peer.wait(timeout=15) == 0


def morning(db, client, sign_in, m, orders):
    sign_in(204)
    checks = ok(client.get('/api/system-settings?breakfast_check=true'))
    assert checks['checks']['Accounting'] == 'Booking IDs and pending meals match'
    send = dict(client_request_id=str(uuid.uuid4()), expected_session_id=5, service_date=DAY,
                booking_id=7, choices=[dict(guest_slot=1, revision=2)])
    sign_in(201)
    assert client.get(LANE + '/plans').status_code == 403
    assert client.post(LANE + '/send', json=send).status_code == 403
    sign_in(202)
    assert client.post(LANE + '/send', json=send, headers={'X-POS-Operator': '201.1'}).status_code == 409
    listing = ok(client.get(LANE + '/plans'))
    assert listing['service_date'] == DAY and listing['rooms'][0]['plans'] == [
        dict(guest_slot=1, revision=2, meal_name='Fixture rice', drink_choice='sikwate', status='planned')]
    stale = dict(send, choices=[dict(guest_slot=1, revision=1)])
    assert client.post(LANE + '/send', json=stale).status_code == 409
    assert client.post(LANE + '/send', json=dict(send, extras=[])).status_code == 422
    receipt = ok(client.post(LANE + '/send', json=send))
    assert ok(client.get(LANE + '/plans'))['rooms'][0]['plans'][0]['status'] == 'reserved'
    assert ok(client.post(LANE + '/send', json=send)) == receipt
    assert orders.run_link_outbox(db)['synced'] == 1
    assert ok(client.get(LANE + '/plans'))['rooms'][0]['plans'][0]['status'] == 'ticketed'
    assert ok(client.post(LANE + '/send', json=send)) == receipt
    assert orders.run_link_outbox(db)['synced'] == 0
    assert client.post(LANE + '/send', json=dict(send, client_request_id=str(uuid.uuid4()))).status_code == 400
    order = db.query(m.PosOrder).one()
    assert order.order_no == receipt['order_no'] and order.cashier_user_id == 202 and order.total_amount == 0
    event = db.query(m.AuditLog).filter_by(action='order.created').one()
    assert (event.actor_user_id, event.actor_username) == (202, 'fixture-reception')
    assert event.created_at and event.entity_id == str(order.id)
    line = db.query(m.PosOrderLine).one()
    drink = db.query(m.BreakfastDrinkTask).one()
    assert line.prep_station == 'kitchen' and 'No salt' in line.note
    assert (drink.meal_line_id, drink.station, drink.drink_choice) == (line.id, 'cafe', 'sikwate')
    assert db.query(m.SyncOutboxEvent).filter_by(event_type='inventory.sale_completed').count() == 1
    assert db.query(m.PosOrderPayment).count() == db.query(m.CashMovement).count() == 0
    sign_in(205)
    food, = ok(client.get('/api/kitchen/tickets?station=kitchen'))
    assert food['line_id'] == line.id and food['order_no'] == receipt['order_no']
    assert not food['guest_name'] and 'unit_price' not in food
    assert ok(client.get(BREAKFAST + '/drink-tasks')) == []
    sign_in(206)
    assert client.get('/api/kitchen/tickets?station=kitchen').status_code == 403
    task, = ok(client.get(BREAKFAST + '/drink-tasks'))
    assert (task['drink_name'], task['order_no']) == ('Sikwate', receipt['order_no'])

    extra = dict(client_request_id=str(uuid.uuid4()), register_session_id=5, booking_id=7, service_date=DAY,
                 expected_additional_price='200.00', extras=[dict(catalog_item_id=8, quantity=1)],
                 choices=[dict(guest_slot=2, charge_kind='additional', catalog_item_id=6, drink_choice='brewed_coffee')])
    for uid in (201, 202):
        sign_in(uid)
        assert client.post(BREAKFAST + '/orders', json=extra).status_code == 403
    sign_in(203)
    sale = ok(client.post(BREAKFAST + '/orders', json=extra))
    assert Decimal(str(sale['total_amount'])) == 290
    assert [Decimal(str(row['unit_price'])) for row in sale['lines']] == [200, 90]
    payment = dict(tender_type='cash', amount_applied=290, amount_received=290, accounting_financial_account_id=1)
    ok(client.post(f"/api/orders/{sale['id']}/pay", json={'payments': [payment]}))
    assert orders.run_link_outbox(db)['synced'] == 1
    tender = db.query(m.PosOrderPayment).one()
    assert (tender.order_id, tender.amount_applied) == (sale['id'], 290)
    assert db.query(m.CashMovement).count() == 1 and db.query(m.RoomChargePosting).count() == 0
    return receipt['order_no']


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 3:
        raise SystemExit(__doc__)
    child = sys.argv[1] == '--accounting'
    backend = Path(sys.argv[2]).resolve() if child else Path(__file__).resolve().parents[1]
    if (backend / '.env').exists() or Path('.env').exists():
        raise SystemExit('Use clean test checkouts without .env files.')
    sys.path.insert(0, str(backend))
    # Never reuse an installed app's integration configuration. Keep only OS
    # paths and, in the worker, the two values from the parent fixture.
    keep = {'PATH', 'SYSTEMROOT', 'TEMP', 'TMP', 'TMPDIR', 'LANG'}
    if child:
        keep.update({'ACCOUNTING_POS_BREAKFAST_KEY', 'ACCOUNTING_BREAKFAST_POS_CATALOG_URL'})
    for key in set(os.environ) - keep:
        del os.environ[key]
    os.environ.update(DATABASE_URL='sqlite://', ENVIRONMENT='test')
    if child:
        accounting()
    else:
        os.environ['ACCOUNTING_POS_BREAKFAST_KEY'] = secrets.token_hex(32)
        pos()
        print('PASS: overnight edit, included send/replay, routing, audit and paid extras')
