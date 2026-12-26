from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import reception_summary as rs
from app.db.database import get_db

KEY = 'a4b8c2d6e1f5a9b3c7d2e6f1a5b9c3d7'


def test_counts_only_and_distinct_orders():
    rows = [
        {'order_id': 1, 'prep_station': 'kitchen', 'kitchen_status': 'queued', 'guest_name': 'private'},
        {'order_id': 1, 'prep_station': 'kitchen', 'kitchen_status': 'ready'},
        {'order_id': 1, 'prep_station': 'cafe', 'kitchen_status': 'acknowledged'},
        {'order_id': 2, 'prep_station': 'unknown', 'kitchen_status': 'in_progress'},
    ]
    result = rs.summarize_lines(rows)
    assert result['kitchen']['active_lines'] == 2
    assert result['kitchen']['active_orders'] == 1
    assert result['cafe']['active_orders'] == 1
    assert result['bar']['active_orders'] == 0
    assert result['unclassified']['active_orders'] == 1
    assert 'private' not in str(result) and 'order_id' not in str(result)


def test_route_gate_privacy_and_no_false_drink_zero(monkeypatch):
    # Mock only the data read; exercise the actual FastAPI auth and response.
    application = FastAPI()
    application.include_router(rs.router, prefix='/api/kitchen')
    application.dependency_overrides[get_db] = lambda: object()
    monkeypatch.setattr(rs, 'list_kitchen_lines', lambda *_a, **_k: [
        {'order_id': 1, 'prep_station': 'bar', 'kitchen_status': 'ready', 'guest_name': 'private'},
    ])
    monkeypatch.setenv('POS_RECEPTION_SUMMARY_KEY', KEY)
    monkeypatch.delenv('POS_RECEPTION_SUMMARY_ENABLED', raising=False)
    monkeypatch.delenv('POS_BREAKFAST_PRESELECTION_ENABLED', raising=False)
    path = '/api/kitchen/operations-summary'
    auth = {'X-POS-Reception-Key': KEY}
    with TestClient(application, client=('127.0.0.1', 50000)) as client:
        assert client.get(path, headers=auth).status_code == 503
        monkeypatch.setenv('POS_RECEPTION_SUMMARY_ENABLED', 'true')
        assert client.get(path).status_code == 401
        assert client.get(path, headers={**auth, 'x-forwarded-for': '192.0.2.1'}).status_code == 404
        result = client.get(path, headers=auth)
        assert result.status_code == 200
        assert result.headers['Cache-Control'] == 'no-store'
        payload = result.json()
        assert payload['stations']['bar']['active_orders'] == 1
        assert payload['breakfast_drinks'] == {'state': 'disabled'}
        assert 'private' not in result.text and 'order_id' not in result.text
        monkeypatch.setenv('POS_BREAKFAST_PRESELECTION_ENABLED', 'true')
        monkeypatch.delenv('POS_BREAKFAST_DRINK_STATION', raising=False)
        assert client.get(path, headers=auth).json()['breakfast_drinks'] == {'state': 'unavailable'}
        monkeypatch.setenv('ACCOUNTING_POS_BREAKFAST_KEY', KEY)
        assert client.get(path, headers=auth).status_code == 503
    with TestClient(application, client=('192.0.2.1', 50000)) as client:
        assert client.get(path, headers=auth).status_code == 404


def test_actual_kds_source_including_prior_day_and_drinks(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.db.database import Base
    from app.models.entities import BreakfastDrinkTask, CatalogItem, Outlet, PosOrder, PosOrderLine, Register, RegisterSession

    monkeypatch.setenv('POS_BREAKFAST_PRESELECTION_ENABLED', 'true')
    monkeypatch.setenv('POS_BREAKFAST_DRINK_STATION', 'cafe')
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        outlet = Outlet(code='R', name='Synthetic only', is_active=True)
        db.add(outlet)
        db.flush()
        register = Register(outlet_id=outlet.id, code='R1', name='Fixture', is_active=True)
        db.add(register)
        db.flush()
        session = RegisterSession(register_id=register.id, session_code='R1', business_date='2026-01-02', status='open')
        item = CatalogItem(menu_item_name='Toast', display_name='Toast', category_name='Food', sku_code='R1')
        db.add_all([session, item])
        db.flush()

        for index, business_date, order_status, line_state in (
            (1, '2026-01-01', 'open', 'queued'),
            (2, '2026-01-02', 'paid', 'ready'),
            (3, '2026-01-02', 'voided', 'queued'),
            (4, '2026-01-02', 'paid', 'served'),
        ):
            order = PosOrder(order_uuid=f'fixture-{index}', order_no=f'fixture-{index}', register_session_id=session.id,
                             register_id=register.id, business_date=business_date, status=order_status)
            db.add(order)
            db.flush()
            line = PosOrderLine(order_id=order.id, catalog_item_id=item.id, item_name_snapshot='Toast',
                                prep_station='coffee' if index == 1 else 'kitchen', kitchen_status=line_state)
            db.add(line)
            db.flush()
            db.add(BreakfastDrinkTask(order_id=order.id, meal_line_id=line.id, guest_slot=1, drink_choice='sikwate',
                                      station='cafe', status='queued' if index != 4 else 'served'))
        db.commit()
        counts = rs.summarize_lines(rs.list_kitchen_lines(db, statuses=list(rs.ACTIVE_LINE_STATES)))
        assert counts['cafe']['active_orders'] == 1  # unserved prior-day ticket
        assert counts['kitchen']['active_orders'] == 1  # exclude voided and served
        drinks = rs.drink_summary(db, '2026-01-02')
        assert drinks == {'state': 'available', 'station': 'cafe', 'task_statuses': {'queued': 1, 'in_progress': 0, 'ready': 0}, 'active_tasks': 1}
        assert db.query(PosOrder).count() == 4
        assert db.query(BreakfastDrinkTask).count() == 4
    engine.dispose()
