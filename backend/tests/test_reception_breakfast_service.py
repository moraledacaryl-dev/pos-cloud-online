from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import reception_summary as rs
from app.db.database import Base, get_db
from app.models.entities import BreakfastDrinkTask, CatalogItem, Outlet, PosOrder, PosOrderLine, Register, RegisterSession
from app.services.breakfast_orders import SOURCE

KEY = 'a4b8c2d6e1f5a9b3c7d2e6f1a5b9c3d7'


def test_actual_pairs_only_scope_and_no_business_mutation(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        outlet = Outlet(code='R', name='Synthetic only', is_active=True)
        db.add(outlet)
        db.flush()
        register = Register(outlet_id=outlet.id, code='R1', name='Fixture', is_active=True)
        db.add(register)
        db.flush()
        session = RegisterSession(register_id=register.id, session_code='R1', business_date='2026-12-27', status='open')
        item = CatalogItem(menu_item_name='Toast', display_name='Toast', category_name='Food', sku_code='R1')
        db.add_all([session, item])
        db.flush()

        def order(index, day, status, source=SOURCE, seats=1, with_pair=True, meal='served', drink='served'):
            row = PosOrder(order_uuid=f'private-fixture-{index}', order_no=f'private-fixture-{index}',
                           register_session_id=session.id, register_id=register.id, business_date=day,
                           status=status, source_channel=source, breakfast_reservation_id=f'private-reservation-{index}',
                           seat_count=seats, guest_name='Private fictional guest')
            db.add(row)
            db.flush()
            if not with_pair:
                return None
            line = PosOrderLine(order_id=row.id, catalog_item_id=item.id, item_name_snapshot='Toast',
                                prep_station='kitchen', kitchen_status=meal, quantity=1)
            db.add(line)
            db.flush()
            task = BreakfastDrinkTask(order_id=row.id, meal_line_id=line.id, guest_slot=1,
                                      drink_choice='brewed_coffee', station='cafe', status=drink)
            db.add(task)
            db.flush()
            return task

        order(1, '2026-12-27', 'paid')
        pending = order(2, '2026-12-27', 'open', meal='ready', drink='queued')
        order(3, '2026-12-27', 'voided')
        order(4, '2026-12-26', 'paid')
        order(5, '2026-12-27', 'paid', source='manual')
        order(6, '2026-12-27', 'paid', with_pair=False)
        db.commit()
        app = FastAPI()
        app.include_router(rs.router, prefix='/api/kitchen')
        app.dependency_overrides[get_db] = lambda: db
        monkeypatch.setattr(rs, 'today_iso', lambda: '2026-12-27')
        monkeypatch.setenv('POS_RECEPTION_SUMMARY_ENABLED', 'true')
        monkeypatch.setenv('POS_RECEPTION_SUMMARY_KEY', KEY)
        monkeypatch.setenv('POS_BREAKFAST_PRESELECTION_ENABLED', 'true')
        monkeypatch.setenv('POS_BREAKFAST_DRINK_STATION', 'cafe')
        monkeypatch.delenv('POS_RECEPTION_BREAKFAST_SERVICE_ENABLED', raising=False)
        path = '/api/kitchen/operations-breakfast-service'
        auth = {'X-POS-Reception-Key': KEY}
        with TestClient(app, client=('127.0.0.1', 50000)) as client:
            assert client.get(path).status_code == 401
            assert client.get(path, headers={**auth, 'x-forwarded-for':'192.0.2.1'}).status_code == 404
            assert client.get(path, headers=auth).json()['service'] == {'state':'disabled','service_date':'2026-12-27'}
            monkeypatch.setenv('POS_RECEPTION_BREAKFAST_SERVICE_ENABLED', 'true')
            response = client.get(path, headers=auth)
            assert response.status_code == 200, response.text
            assert response.headers['Cache-Control'] == 'no-store'
            result = response.json()
            assert result['scope'] == 'canonical_pos_paired_breakfast_tasks_only'
            assert result['service'] == {
                'state':'available','service_date':'2026-12-27','drink_station':'cafe',
                'paired_guest_slots':2,'fully_served_guest_slots':1,'not_fully_served_guest_slots':1,
                'meal_task_statuses':{'queued':0,'acknowledged':0,'in_progress':0,'ready':1,'served':1},
                'drink_task_statuses':{'queued':1,'in_progress':0,'ready':0,'served':1},
                'unpaired_breakfast_orders':1,
            }
            assert 'private-' not in response.text and 'Private fictional guest' not in response.text
            assert db.query(PosOrder).count() == 6
            assert db.query(BreakfastDrinkTask).count() == 5
            pending.station = 'bar'
            db.commit()
            assert client.get(path, headers=auth).json()['service'] == {'state':'unavailable','service_date':'2026-12-27'}
            pending.station = 'cafe'
            pending_order = db.get(PosOrder, pending.order_id)
            pending_order.seat_count = 2
            db.commit()
            assert client.get(path, headers=auth).json()['service'] == {'state':'unavailable','service_date':'2026-12-27'}
            monkeypatch.setenv('POS_BREAKFAST_PRESELECTION_ENABLED', 'false')
            assert client.get(path, headers=auth).json()['service']['state'] == 'disabled'
    engine.dispose()
