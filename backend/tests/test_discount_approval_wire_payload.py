"""Exercise the actual browser-shaped order/approval API, no live records."""
from app.models.entities import CatalogItem, ManagerApproval, Outlet, PosOrder, Register
from app.schemas.common import RegisterSessionOpen
from app.services.pos_service import open_register_session
from tests.test_staff_password_change import OWNER, bearer, login
from tests.test_staff_password_change import synthetic as _synthetic_fixture

# Expose the shared pytest fixture without shadowing an imported name.
synthetic = _synthetic_fixture


def seed_order_context(synthetic):
    client, factory = synthetic
    owner = bearer(login(client, 'test-owner', OWNER).json())
    cashier = bearer(login(client, 'legacy', OWNER).json())
    with factory() as db:
        outlet = Outlet(code='AUDIT', name='Synthetic Outlet', business_unit='F&B', is_active=True)
        db.add(outlet)
        db.flush()
        register = Register(outlet_id=outlet.id, code='AUDIT', name='Synthetic Drawer', accounting_financial_account_id=1, accounting_financial_account_code='CASH-SYN', is_active=True)
        item = CatalogItem(menu_item_name='Synthetic Pasta', display_name='Synthetic Pasta',
                           sku_code='AUDIT-REGULAR', category_name='Meals', module_slug='restaurant',
                           prep_station='kitchen', price=135, is_active=True, is_available=True)
        db.add_all([register, item])
        db.commit()
        owner_id = client.get('/api/auth/me', headers=owner).json()['id']
        session = open_register_session(db, RegisterSessionOpen(
            register_id=register.id, business_date='2026-12-24', shift_name='Synthetic',
            opening_float=0), user_id=owner_id)
        item_id, session_id = item.id, session['id']
    return client, factory, cashier, item_id, session_id


def approve(client, cashier, payload, order_id=None):
    return client.post('/api/approvals/authorize', headers=cashier, json={
        'manager_username': 'test-owner', 'manager_password': OWNER,
        'approval_type': 'discount', 'entity_type': 'order', 'entity_id': order_id,
        'requested_reason': 'Synthetic account-authorized discount', 'protected_payload': payload})


def browser_payload(item_id, session_id):
    return {'register_session_id': session_id, 'order_type': 'dine_in',
            'source_channel': 'pos', 'guest_name': 'Demo guest', 'service_area': 'Lobby',
            'table_label': 'L2', 'seat_count': None, 'note': None,
            'lines': [{'catalog_item_id': item_id, 'quantity': 1, 'unit_price': 135,
                       'discount_amount': 30, 'modifiers': [], 'note': 'Sample approved discount'}]}


def test_manager_grant_binds_actual_existing_order_wire_payload(synthetic):
    client, factory, cashier, item, session_id = seed_order_context(synthetic)
    raw = browser_payload(item, session_id)
    initial = {**raw, 'note': 'Prior note', 'lines': [{**raw['lines'][0], 'discount_amount': 0}]}
    created = client.post('/api/orders', headers=cashier, json=initial)
    assert created.status_code == 200, created.text
    order_id = created.json()['id']

    grant = approve(client, cashier, raw, order_id)
    assert grant.status_code == 200, grant.text
    uuid = grant.json()['approval_uuid']

    # Change either a financial value or an explicitly null update field.
    # Both must be rejected without consuming the valid grant.
    altered = {**raw, 'lines': [{**raw['lines'][0], 'discount_amount': 31}], 'approval_grant_uuid': uuid}
    bad = client.put(f'/api/orders/{order_id}', headers=cashier, json=altered)
    assert bad.status_code == 400 and 'payload' in bad.text, bad.text
    omitted = {key: value for key, value in raw.items() if key != 'note'}
    bad = client.put(f'/api/orders/{order_id}', headers=cashier, json={**omitted, 'approval_grant_uuid': uuid})
    assert bad.status_code == 400 and 'payload' in bad.text, bad.text
    # The old browser included the uneditable create-only register ID; a
    # mismatched session is not a valid discount authorization.
    wrong_session = approve(client, cashier, {**raw, 'register_session_id': session_id + 1}, order_id)
    assert wrong_session.status_code == 403
    unknown = approve(client, cashier, {**raw, 'unrecognized_financial_effect': 1}, order_id)
    assert unknown.status_code == 403
    with factory() as db:
        assert db.get(PosOrder, order_id).discount_amount == 0
        assert db.query(ManagerApproval).filter_by(approval_uuid=uuid).one().status == 'approved'

    # The new browser omits the create-only key. The legacy key was verified
    # against the persisted order at authorization, not a mutable order field.
    update = {key: value for key, value in raw.items() if key != 'register_session_id'}
    saved = client.put(f'/api/orders/{order_id}', headers=cashier, json={**update, 'approval_grant_uuid': uuid})
    assert saved.status_code == 200, saved.text
    result = saved.json()
    assert result['id'] == order_id
    assert float(result['total_amount']) == 105
    assert float(result['discount_amount']) == 30
    assert float(result['lines'][0]['unit_price']) == 135
    assert result['note'] is None
    replay = client.put(f'/api/orders/{order_id}', headers=cashier, json={**update, 'approval_grant_uuid': uuid})
    assert replay.status_code == 400 and 'consumed' in replay.text, replay.text
    held = client.post(f'/api/orders/{order_id}/hold', headers=cashier)
    assert held.status_code == 200, held.text
    assert held.json()['status'] == 'held'
    with factory() as db:
        assert db.query(PosOrder).count() == 1
        assert db.query(ManagerApproval).filter_by(approval_uuid=uuid).one().status == 'consumed'


def test_manager_grant_binds_discounted_order_creation_and_idempotency(synthetic):
    client, factory, cashier, item, session_id = seed_order_context(synthetic)
    raw = {**browser_payload(item, session_id), 'client_request_id': '5243fc26-f55b-4321-9ba3-acc311a0a3fe'}
    grant = approve(client, cashier, raw)
    assert grant.status_code == 200, grant.text
    uuid = grant.json()['approval_uuid']
    body = {**raw, 'approval_grant_uuid': uuid}
    saved = client.post('/api/orders', headers=cashier, json=body)
    assert saved.status_code == 200, saved.text
    assert float(saved.json()['total_amount']) == 105
    replay = client.post('/api/orders', headers=cashier, json=body)
    assert replay.status_code == 200 and replay.json()['id'] == saved.json()['id'], replay.text
    altered = {**body, 'lines': [{**raw['lines'][0], 'discount_amount': 31}]}
    bad = client.post('/api/orders', headers=cashier, json=altered)
    assert bad.status_code == 409, bad.text
    with factory() as db:
        assert db.query(PosOrder).count() == 1
        assert db.query(ManagerApproval).filter_by(approval_uuid=uuid).one().status == 'consumed'
