"""Group 17: safe modifier selection and failure-atomic order edits."""

import json
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.database import Base
from app.models.entities import CatalogItem, Outlet, PosOrder, Register
from app.schemas.common import OrderCreate, OrderUpdate, RegisterSessionOpen
from app.services.order_pricing_domain import validated_modifier_total
from app.services.pos_service import create_order, open_register_session, update_order

GROUPS = [
    {
        'id': 'shot',
        'mode': 'single',
        'options': [{'label': 'Extra shot', 'price_delta': '20'}],
    },
    {
        'id': 'sinkers',
        'mode': 'multi',
        'options': [
            {'label': 'Pearls', 'price_delta': '10'},
            {'label': 'Jelly', 'price_delta': '15'},
        ],
    },
]


def test_modifier_total_accepts_exact_cent_multi_and_single_options():
    selections = [
        {'id': 'shot', 'labels': ['Extra shot']},
        {'id': 'sinkers', 'labels': ['Pearls', 'Jelly']},
    ]
    assert validated_modifier_total('Coffee', json.dumps(GROUPS), selections) == Decimal('45.00')
    assert validated_modifier_total('Coffee', json.dumps(GROUPS), []) == Decimal('0')
    assert validated_modifier_total('Coffee', None, None) == Decimal('0')


@pytest.mark.parametrize(('selections', 'message'), [
    ([{'id': 'shot', 'labels': ['Extra shot']}, {'id': 'shot', 'labels': ['Extra shot']}], 'group is selected more than once'),
    ([{'id': 'sinkers', 'labels': ['Pearls', 'Pearls']}], 'option is selected more than once'),
    ([{'id': 'shot', 'labels': ['Extra shot', 'Extra shot']}], 'option is selected more than once'),
    ([{'id': 'shot', 'labels': ['Extra shot', 'Something']}], 'allows only one selection'),
    ([{'id': 'other', 'labels': []}], 'invalid modifier group'),
    ([{'id': 'sinkers', 'labels': ['Other']}], 'invalid modifier option'),
    ([{'id': 'sinkers', 'labels': 'Pearls'}], 'labels are invalid'),
    ([{'id': 'sinkers', 'labels': [10]}], 'labels are invalid'),
    (['not a selection'], 'selections are invalid'),
])
def test_invalid_modifier_shapes_fail_as_client_errors(selections, message):
    with pytest.raises(ValueError, match=message):
        validated_modifier_total('Coffee', json.dumps(GROUPS), selections)


@pytest.mark.parametrize('raw', ['{broken', '{}', 'false'])
def test_invalid_config_is_not_silently_accepted(raw):
    with pytest.raises(ValueError, match='configuration is invalid'):
        validated_modifier_total('Coffee', raw, [])


def test_nonfinite_modifier_amount_is_rejected():
    groups = [{'id': 'shot', 'mode': 'single', 'options': [{'label': 'Bad', 'price_delta': 'NaN'}]}]
    with pytest.raises(ValueError, match='finite'):
        validated_modifier_total('Coffee', json.dumps(groups), [{'id': 'shot', 'labels': ['Bad']}])


@pytest.fixture
def db():
    engine = create_engine('sqlite:///:memory:', future=True)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, future=True)
    with Session() as session:
        yield session
    engine.dispose()


def _order_context(db):
    outlet = Outlet(code='CAFE', name='Cafe', business_unit='F&B', is_active=True)
    db.add(outlet)
    db.flush()
    register = Register(
        outlet_id=outlet.id, code='MAIN', name='Main',
        accounting_financial_account_id=1, accounting_financial_account_code='CASH-CAFE',
        is_active=True,
    )
    db.add(register)
    item = CatalogItem(
        menu_item_name='Coffee', display_name='Coffee', category_name='Drinks',
        module_slug='cafe', prep_station='bar', price=Decimal('100'),
        modifier_groups_json=json.dumps(GROUPS), is_active=True, is_available=True,
    )
    db.add(item)
    db.commit()
    session = open_register_session(db, RegisterSessionOpen(
        register_id=register.id, business_date='2026-04-19',
        shift_name='AM', opening_float=0,
    ))
    return item.id, session['id']


def test_modifier_price_is_server_authoritative_at_checkout(db):
    item_id, session_id = _order_context(db)
    selected = [{'id': 'shot', 'labels': ['Extra shot']}]
    order = create_order(db, OrderCreate(register_session_id=session_id, lines=[
        {'catalog_item_id': item_id, 'quantity': 2, 'unit_price': 120, 'modifiers': selected},
    ]))
    assert Decimal(str(order['total_amount'])) == Decimal('240.00')
    with pytest.raises(ValueError, match='price does not match'):
        create_order(db, OrderCreate(register_session_id=session_id, lines=[
            {'catalog_item_id': item_id, 'quantity': 1, 'unit_price': 100, 'modifiers': selected},
        ]))
    db.rollback()


def test_rejected_modifier_edit_keeps_original_lines_and_totals_before_rollback(db):
    item_id, session_id = _order_context(db)
    order = create_order(db, OrderCreate(register_session_id=session_id, lines=[
        {'catalog_item_id': item_id, 'quantity': 1, 'unit_price': 100},
    ]))
    original_row = db.get(PosOrder, order['id'])
    original_line_id = original_row.lines[0].id

    # A valid first line followed by an invalid second line must not erase or
    # stage replacements for the original lines, even before caller rollback.
    with pytest.raises(ValueError, match='option is selected more than once'):
        update_order(db, order['id'], OrderUpdate(lines=[
            {'catalog_item_id': item_id, 'quantity': 2, 'unit_price': 100},
            {'catalog_item_id': item_id, 'quantity': 1, 'unit_price': 120,
             'modifiers': [{'id': 'sinkers', 'labels': ['Pearls', 'Pearls']}]},
        ]))
    assert [line.id for line in original_row.lines] == [original_line_id]
    assert original_row.lines[0].quantity == Decimal('1.0000')
    assert Decimal(str(original_row.total_amount)) == Decimal('100.00')
    db.rollback()
    persisted = db.get(PosOrder, order['id'])
    assert [line.id for line in persisted.lines] == [original_line_id]
    assert Decimal(str(persisted.total_amount)) == Decimal('100.00')


def test_modifier_presence_on_original_create_and_replay(db):
    from uuid import uuid4

    from app.services.pos_service import OrderCreateReplayConflict

    item, session = _order_context(db)
    key = str(uuid4())
    omitted = {'catalog_item_id': item}
    empty = {**omitted, 'modifiers': []}

    def request(lines):
        return OrderCreate(register_session_id=session, client_request_id=key, lines=lines)

    order = create_order(db, request([omitted, empty]))
    assert 'modifier_evidence' not in order['lines'][0]
    assert order['lines'][1]['modifier_evidence'] == []
    assert create_order(db, request([omitted, empty]))['creation_replayed']
    with pytest.raises(OrderCreateReplayConflict):
        create_order(db, request([empty, omitted]))
    # Historical requests had no presence mask. Preserve their original digest.
    db.get(PosOrder, order['id']).creation_modifier_presence = None
    db.commit()
    assert create_order(db, request([empty, omitted]))['creation_replayed']


def test_original_choices_survive_catalog_change_and_hold_inventory(db):
    from uuid import uuid4

    from app.models.entities import SyncOutboxEvent
    from app.schemas.common import OrderPayPayload
    from app.services.inventory_integration import enqueue_inventory_event
    from app.services.inventory_reversal_evidence import original_sale
    from app.services.pos_service import pay_order

    item, session = _order_context(db)
    catalog = db.get(CatalogItem, item)
    catalog.external_sku_id = 91
    groups = json.loads(catalog.modifier_groups_json)
    groups[1]['options'][1]['id'] = 'jelly'
    catalog.modifier_groups_json = json.dumps(groups)
    db.commit()
    request = OrderCreate(register_session_id=session, client_request_id=str(uuid4()), lines=[
        {'catalog_item_id': item, 'modifiers': [
            {'id': 'sinkers', 'labels': ['Jelly', 'Pearls'], 'option_id': 'client-guess'},
        ]},
    ])
    order = create_order(db, request)
    expected = [{'group_id': 'sinkers', 'options': [
        {'option_id': 'jelly', 'label': 'Jelly', 'price_delta': '15.00'},
        {'option_id': None, 'label': 'Pearls', 'price_delta': '10.00'},
    ]}]
    assert order['lines'][0]['modifier_evidence'] == expected
    order = pay_order(db, order['id'], OrderPayPayload(payments=[
        {'tender_type': 'cash', 'amount_applied': 125, 'amount_received': 125},
    ]), commit=False)
    finalized = db.query(SyncOutboxEvent).filter_by(event_type='order.finalized').one()
    sale = enqueue_inventory_event(db, order, 'sale_completed')
    original = json.loads(sale.payload_json)
    assert not original['lines']
    assert original['_unmapped_lines'][0]['reason'] == 'modifier_mapping_required'
    groups[1]['options'][1]['id'] = 'replacement'
    catalog.modifier_groups_json = json.dumps(groups)
    db.commit()
    replay = create_order(db, request)
    assert replay['lines'][0]['modifier_evidence'] == expected
    assert json.loads(finalized.payload_json)['lines'][0]['modifier_evidence'] == expected
    assert enqueue_inventory_event(db, replay, 'sale_completed').id == sale.id
    void = enqueue_inventory_event(db, replay, 'sale_voided')
    assert json.loads(void.payload_json)['_unmapped_lines'] == original['_unmapped_lines']
    assert json.loads(sale.payload_json) == original
    with pytest.raises(ValueError, match='requires review'):
        original_sale(db, order['id'], order['order_uuid'], synced=False)


def test_equal_price_modifier_edits_do_not_reuse_accepted_tickets(db):
    item, session = _order_context(db)
    catalog = db.get(CatalogItem, item)
    groups = json.loads(catalog.modifier_groups_json)
    groups[1]['options'][1]['price_delta'] = '10'
    catalog.modifier_groups_json = json.dumps(groups)
    db.commit()

    def line(label):
        return {'catalog_item_id': item, 'quantity': 1, 'modifiers': [{'id': 'sinkers', 'labels': [label]}]}

    order = create_order(db, OrderCreate(register_session_id=session, lines=[line('Jelly')]))
    saved = db.get(PosOrder, order['id']).lines[0]
    saved.kitchen_status = 'ready'
    db.commit()
    with pytest.raises(ValueError, match='Kitchen has already acted'):
        update_order(db, order['id'], OrderUpdate(lines=[line('Pearls')]))
    assert json.loads(saved.modifier_evidence_json)[0]['options'][0]['label'] == 'Jelly'


def test_legacy_default_empty_does_not_invent_evidence_or_recreate_ready_ticket(db):
    item, session = _order_context(db)
    order = create_order(db, OrderCreate(register_session_id=session, lines=[{'catalog_item_id': item}]))
    saved = db.get(PosOrder, order['id']).lines[0]
    saved.kitchen_status = 'ready'
    ticket_id = saved.id
    db.commit()
    result = update_order(db, order['id'], OrderUpdate(lines=[
        {'catalog_item_id': item, 'quantity': 1, 'modifiers': []},
    ]))
    assert result['lines'][0]['id'] == ticket_id
    assert 'modifier_evidence' not in result['lines'][0]


def test_typed_catalog_identifiers_and_ambiguous_duplicate_group(db):
    item, session = _order_context(db)
    catalog = db.get(CatalogItem, item)
    groups = json.loads(catalog.modifier_groups_json)
    groups[0]['id'] = 7
    groups[0]['options'][0]['id'] = 8
    catalog.modifier_groups_json = json.dumps(groups)
    db.commit()
    request = OrderCreate(register_session_id=session, lines=[
        {'catalog_item_id': item, 'modifiers': [{'id': '7', 'labels': ['Extra shot']}]},
    ])
    order = create_order(db, request)
    assert order['lines'][0]['modifier_evidence'] == [{
        'group_id': 7, 'options': [{'option_id': 8, 'label': 'Extra shot', 'price_delta': '20.00'}],
    }]
    groups.append({**groups[0], 'id': '7'})
    catalog.modifier_groups_json = json.dumps(groups)
    db.commit()
    with pytest.raises(ValueError, match='group identity is ambiguous'):
        create_order(db, request)


def test_reopen_selected_ticket_keeps_exact_original_selection(db):
    item, session = _order_context(db)
    selection = [{'id': 'sinkers', 'labels': ['Jelly', 'Pearls']}]
    request = OrderCreate(register_session_id=session, lines=[
        {'catalog_item_id': item, 'quantity': 1, 'modifiers': selection},
    ])
    order = create_order(db, request)
    saved = db.get(PosOrder, order['id']).lines[0]
    saved.kitchen_status = 'ready'
    ticket_id = saved.id
    db.commit()
    result = update_order(db, order['id'], OrderUpdate(lines=[
        {'catalog_item_id': item, 'quantity': 1, 'modifiers': selection, 'unit_price': 125},
    ]))
    assert result['lines'][0]['id'] == ticket_id
    assert result['lines'][0]['modifier_evidence'] == order['lines'][0]['modifier_evidence']


@pytest.mark.parametrize('fresh', [False, True])
def test_modifier_migration_keeps_legacy_choices_unknown(fresh):
    from importlib.util import module_from_spec, spec_from_file_location
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect
    version_path = Path(__file__).resolve().parents[1] / 'alembic/versions/0019_pos_modifier_evidence.py'
    spec = spec_from_file_location('modifier_migration', version_path)
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine('sqlite:///:memory:')
    with engine.begin() as con:
        if fresh:
            Base.metadata.create_all(con)
        else:
            con.exec_driver_sql('CREATE TABLE pos_orders (id INTEGER PRIMARY KEY)')
            con.exec_driver_sql('CREATE TABLE pos_order_lines (id INTEGER PRIMARY KEY)')
            con.exec_driver_sql('INSERT INTO pos_orders VALUES (1)')
            con.exec_driver_sql('INSERT INTO pos_order_lines VALUES (1)')
        with Operations.context(MigrationContext.configure(con)):
            migration.upgrade()
            for table, field in migration.FIELDS:
                assert {c['name']: c for c in inspect(con).get_columns(table)}[field]['nullable']
                if not fresh:
                    assert con.exec_driver_sql(f'SELECT {field} FROM {table}').scalar() is None
            if not fresh:
                for table, field in migration.FIELDS:
                    con.exec_driver_sql(f"UPDATE {table} SET {field} = '[]'")
                    with pytest.raises(RuntimeError, match='Original POS modifier evidence exists'):
                        migration.downgrade()
                    for name, column in migration.FIELDS:
                        assert column in {c['name']: c for c in inspect(con).get_columns(name)}
                    assert con.exec_driver_sql(f'SELECT {field} FROM {table}').scalar() == '[]'
                    con.exec_driver_sql(f'UPDATE {table} SET {field} = NULL')
            migration.downgrade()
            for table, field in migration.FIELDS:
                assert field not in {c['name'] for c in inspect(con).get_columns(table)}
    engine.dispose()
