"""Fictional exact identity/station scope; no production or external calls."""
import asyncio
import json

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import auth, breakfast, kitchen, recipes
from app.api.deps import get_current_user
from app.db.database import Base, get_db
from app.models.entities import CatalogItem, Outlet, PosOrder, PosOrderLine, Register, RegisterSession, Role, SystemSetting, User, UserRole
from app.models.staff_identity import PosUserStaffLink, StaffIdentity
from app.services import breakfast_preparation as prep
from app.services.kds_stream import publish_kds_event, stream_kds_events
from app.services.kds_stream_security import consume_stream_ticket
from app.services.permission_service import ensure_permissions_seed


@pytest.fixture
def fixture(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    users, staff = {}, {}
    with Session(engine) as db:
        ensure_permissions_seed(db)
        for n, role in enumerate(('owner', 'manager', 'kitchen', 'barista', 'kitchen_barista', 'staff'), 1):
            user=User(username=f'fixture-{role}',role=role,is_active=True,hashed_password='fixture',must_change_password=False)
            identity=StaffIdentity(source_staff_id=500+n,employee_code=f'FIXTURE-{n}',display_name=f'Fixture {role}',is_active=True)
            db.add_all([user,identity]);db.flush()
            db.add(PosUserStaffLink(user_id=user.id,staff_identity_id=identity.id));db.flush()
            users[role],staff[role]=user.id,identity.source_staff_id
        outlet=Outlet(code='FIX',name='Fixture',business_unit='F&B');db.add(outlet);db.flush()
        register=Register(outlet_id=outlet.id,code='FIX-REG',name='Fixture register');db.add(register);db.flush()
        shift=RegisterSession(session_code='FIX-SHIFT',register_id=register.id,business_date='2026-12-29',status='open')
        item=CatalogItem(menu_item_name='Fixture item',display_name='Fixture item',price=100)
        db.add_all([shift,item]);db.flush()
        order=PosOrder(order_uuid='fixture-order',order_no='FIX-ORDER',register_session_id=shift.id,register_id=register.id,business_date='2026-12-29',status='sent',kitchen_status='queued');db.add(order);db.flush()
        lines={}
        for name, station in [('food','restaurant'),('coffee','cafe'),('bar','bar')]:
            line=PosOrderLine(order_id=order.id,catalog_item_id=item.id,item_name_snapshot=name,quantity=1,unit_price=100,line_total=100,prep_station=station,kitchen_status='queued')
            db.add(line);db.flush();lines[name]=line.id
        db.commit()
    assignments={role:stations for role, stations in [('kitchen',['kitchen']),('barista',['cafe']),('kitchen_barista',['kitchen','cafe']),('staff',['kitchen']),('manager',['bar'])]}
    monkeypatch.setenv('POS_KDS_STATION_SCOPE_ENABLED','true')
    monkeypatch.setenv('POS_KDS_STATION_SCOPE_JSON',json.dumps([{'pos_user_id':users[role],'source_staff_id':staff[role],'stations':stations} for role,stations in assignments.items()]))
    monkeypatch.setattr('app.services.kds_stream_security.settings.environment','test')
    monkeypatch.setattr(kitchen,'SessionLocal',lambda:Session(engine))
    monkeypatch.setattr('app.services.pos_service._publish_kds_refresh',lambda *a,**kw:None)
    active={'role':'kitchen'}
    service=FastAPI()
    for module in (auth,kitchen,recipes,breakfast): service.include_router(module.router,prefix='/'+module.__name__.split('.')[-1])
    def test_db():
        with Session(engine) as db: yield db
    def test_user():
        with Session(engine) as db: yield db.get(User,users[active['role']])
    service.dependency_overrides[get_db]=test_db;service.dependency_overrides[get_current_user]=test_user
    with TestClient(service) as client:
        def add_operator(request): request.headers.setdefault('X-POS-Operator',f'{users[active["role"]]}.1')
        client.event_hooks['request']=[add_operator]
        yield client,engine,active,users,staff,lines
    engine.dispose()


def test_scope_read_and_role_hints_reject_other_station_all_expo_and_staff(fixture):
    client,engine,active,users,staff,lines=fixture
    assert client.get('/auth/me').json()['kds_station_scope']==['kitchen']
    assert [x['line_id'] for x in client.get('/kitchen/tickets?station=kitchen').json()]==[lines['food']]
    for station in ('cafe','bar','expo','pass','restaurant',''):
        assert client.get('/kitchen/tickets',params={'station':station}).status_code==403
    active['role']='barista'
    assert client.get('/auth/me').json()['kds_station_scope']==['cafe']
    assert [x['line_id'] for x in client.get('/kitchen/tickets?station=cafe').json()]==[lines['coffee']]
    active['role']='manager'
    assert [x['line_id'] for x in client.get('/kitchen/tickets?station=bar').json()]==[lines['bar']]
    assert client.get('/kitchen/tickets').status_code==403
    active['role']='staff'
    assert client.get('/kitchen/tickets?station=kitchen').status_code==403
    active['role']='owner'
    assert len(client.get('/kitchen/tickets').json())==3
    assert client.get('/kitchen/tickets?station=expo').status_code==200


def test_locked_status_and_ticket_recipe_do_not_expose_unauthorized_line(fixture):
    client,engine,active,users,staff,lines=fixture
    status={'kitchen_status':'ready'}
    assert client.post(f'/kitchen/lines/{lines["coffee"]}/status',json=status).status_code==404
    assert client.post('/kitchen/lines/99999/status',json=status).status_code==404
    assert client.get(f'/recipes/ticket/{lines["coffee"]}').status_code==404
    assert client.get(f'/recipes/ticket/{lines["food"]}').json()=={'availability':'unlinked'}
    assert client.post(f'/kitchen/lines/{lines["food"]}/status',json=status).status_code==200
    with Session(engine) as db:
        assert db.get(PosOrderLine,lines['food']).kitchen_status=='ready'
        assert db.get(PosOrderLine,lines['coffee']).kitchen_status=='queued'
        assert db.get(PosOrderLine,lines['food']).acknowledged_by_user_id==users['kitchen']


def test_stream_ticket_and_existing_revalidation_refuse_other_station_and_inactive_identity(fixture):
    client,engine,active,users,staff,lines=fixture
    assert client.post('/kitchen/stream-ticket',json={'station':'cafe'}).status_code==403
    assert client.post('/kitchen/stream-ticket',json={'station':''}).status_code==403
    issued=client.post('/kitchen/stream-ticket',json={'station':'kitchen'}).json()
    ticket=consume_stream_ticket(issued['ticket'],requested_station='kitchen')
    assert kitchen._validate_ticket_user(ticket).id==users['kitchen']
    assert client.get('/kitchen/stream-metrics').status_code==403
    with Session(engine) as db:
        db.query(StaffIdentity).filter_by(source_staff_id=staff['kitchen']).update({'is_active':False});db.commit()
    with pytest.raises(HTTPException) as denied: kitchen._validate_ticket_user(ticket,check_permissions=False)
    assert denied.value.status_code==403
    assert client.get('/auth/me').json()['kds_station_scope']==[]
    assert client.get('/kitchen/tickets?station=kitchen').status_code==403


def test_dual_station_follows_both_workspace_switches_and_explicit_named_link(fixture):
    client,engine,active,users,staff,lines=fixture
    active['role']='kitchen_barista'
    assert client.get('/auth/me').json()['ticket_stations']==['kitchen','cafe']
    assert client.get('/kitchen/tickets?station=cafe').status_code==200
    assert client.get('/kitchen/tickets?station=bar').status_code==403
    with Session(engine) as db:
        db.add(SystemSetting(key='operational_role_access.barista',value_json=json.dumps({'tickets':False,'terminal':False,'recipes':True})));db.commit()
    assert client.get('/auth/me').json()['ticket_stations']==['kitchen']
    assert client.get('/kitchen/tickets?station=cafe').status_code==403
    assert client.get('/kitchen/tickets?station=kitchen').status_code==200


def test_malformed_duplicate_mapping_holds_staff_but_flag_off_preserves_legacy(fixture,monkeypatch):
    client,engine,active,users,staff,lines=fixture
    monkeypatch.setenv('POS_KDS_STATION_SCOPE_JSON','[{"pos_user_id":1,"pos_user_id":2,"source_staff_id":3,"stations":["cafe"]}]')
    assert client.get('/kitchen/tickets?station=kitchen').status_code==403
    active['role']='owner';assert client.get('/kitchen/tickets').status_code==200
    active['role']='kitchen';monkeypatch.setenv('POS_KDS_STATION_SCOPE_ENABLED','false')
    assert 'kds_station_scope' not in client.get('/auth/me').json()
    assert client.get('/kitchen/tickets?station=cafe').status_code==200


def test_breakfast_only_secondary_role_retains_drinks_without_general_cafe_scope(fixture,monkeypatch):
    client,engine,active,users,staff,lines=fixture
    monkeypatch.setenv('POS_BREAKFAST_PRESELECTION_ENABLED','true');monkeypatch.setenv('POS_BREAKFAST_DRINK_STATION','cafe')
    with Session(engine) as db:
        user=db.get(User,users['kitchen'])
        assert prep.roles(db,user)==(True,False)
        barista=db.query(Role).filter_by(code='barista').one()
        db.add(UserRole(user_id=user.id,role_id=barista.id));db.commit()
        assert prep.roles(db,user)==(True,True)
    assert client.get('/kitchen/tickets?station=cafe').status_code==403
    assert client.get('/kitchen/tickets?station=kitchen').status_code==200


def test_scoped_event_redacts_mixed_order_payload():
    async def go():
        stream=stream_kds_events('kitchen',redact_payloads=True)
        await anext(stream)
        await publish_kds_event('ticket_line_updated',{'line_id':999,'order_no':'FIX-PRIVATE'},stations=['kitchen','cafe'])
        frame=await anext(stream)
        assert 'event: ticket_line_updated' in frame and 'data: {}' in frame
        assert '999' not in frame and 'FIX-PRIVATE' not in frame
        await stream.aclose()
    asyncio.run(go())


def test_shared_device_stale_operator_same_or_different_station_is_denied(fixture):
    client,engine,active,users,staff,lines=fixture
    active['role']='kitchen_barista'
    stale={'X-POS-Operator':f'{users["kitchen"]}.1'}
    assert client.get('/kitchen/tickets?station=kitchen',headers=stale).status_code==409
    assert client.post(f'/kitchen/lines/{lines["food"]}/status',json={'kitchen_status':'ready'},headers=stale).status_code==409
    assert client.post('/kitchen/stream-ticket',json={'station':'kitchen'},headers=stale).status_code==409
    assert client.get(f'/recipes/ticket/{lines["food"]}',headers=stale).status_code==409
    with Session(engine) as db: assert db.get(PosOrderLine,lines['food']).kitchen_status=='queued'
    assert client.get('/kitchen/tickets?station=kitchen').status_code==200
