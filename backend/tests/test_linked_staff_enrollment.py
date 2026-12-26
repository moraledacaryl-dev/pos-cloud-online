"""Fictional identities only; no production network or credentials."""
from test_staff_password_change import OWNER, PERSONAL, bearer, change, login, synthetic  # noqa: F401

from app.api import auth
from app.models.entities import AuditLog, Permission, Role, SystemSetting, User, UserPermissionOverride, UserRole
from app.models.staff_identity import PosUserStaffLink, StaffIdentity
from app.services.auth_service import verify_password
from app.services.permission_service import get_user_permission_keys

PATH = '/api/auth/users/enroll-staff'


def add_identity(factory, n, active=True):
    with factory() as db:
        obj = StaffIdentity(source_staff_id=1000+n, employee_code=f'SYNTH-{n}', display_name=f'Fictional Worker {n}', is_active=active)
        db.add(obj); db.commit()
        return obj.id


def test_owner_reset_creates_one_linked_nonoperational_user(synthetic):  # noqa: F811
    client, factory = synthetic
    owner = login(client, 'test-owner', OWNER).json()
    identity_id = add_identity(factory, 1)
    payload = {'staff_identity_id': identity_id, 'role': 'staff', 'credential_delivery': 'owner_reset'}
    res = client.post(PATH, headers=bearer(owner), json=payload)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body['linked'] and body['staff_identity_id'] == identity_id and body['must_change_password']
    assert body['requires_owner_reset'] and 'temporary_password' not in body
    assert 'no-store' in res.headers['cache-control']
    with factory() as db:
        user = db.get(User, body['id'])
        assert user.role == 'staff' and user.must_change_password
        assert user.hashed_password and db.query(PosUserStaffLink).filter_by(user_id=user.id, staff_identity_id=identity_id).count() == 1
        owner_role = db.query(Role).filter_by(code='owner').one()
        cash = db.query(Permission).filter_by(key='cash.manage').one()
        db.add(UserRole(user_id=user.id, role_id=owner_role.id))
        db.add(UserPermissionOverride(user_id=user.id, permission_id=cash.id, is_allowed=True))
        db.commit()
        assert get_user_permission_keys(db, user) == set()
    assert client.post(PATH, headers=bearer(owner), json=payload).status_code == 409
    with factory() as db:
        assert db.query(User).filter_by(username='synth-1').count() == 1


def test_show_once_first_change_and_all_operations_denied(synthetic):  # noqa: F811
    client, factory = synthetic
    owner = login(client, 'test-owner', OWNER).json()
    identity_id = add_identity(factory, 2)
    response = client.post(PATH, headers=bearer(owner), json={'staff_identity_id': identity_id,'role':'staff','credential_delivery':'show_once'})
    assert response.status_code == 200, response.text
    body = response.json()
    temporary = body['temporary_password']
    with factory() as db:
        assert verify_password(temporary, db.get(User, body['id']).hashed_password)
        assert not any(temporary in (a.details_json or '') for a in db.query(AuditLog).all())
    creds = login(client, body['username'], temporary).json()
    assert creds['user']['must_change_password']
    assert client.get('/api/catalog/items', headers=bearer(creds)).status_code == 428
    changed = change(client, creds, temporary, PERSONAL)
    assert changed.status_code == 200
    user = changed.json()
    assert user['user']['permissions'] == []
    assert client.get('/api/auth/me', headers=bearer(user)).status_code == 200
    for path in ['/api/auth/users','/api/catalog/items','/api/kitchen/tickets','/api/orders','/api/dashboard/summary']:
        assert client.get(path, headers=bearer(user)).status_code == 403
    assert client.post(PATH, headers=bearer(user), json={'staff_identity_id': identity_id,'role':'staff'}).status_code == 403
    dup = client.post(PATH, headers=bearer(owner), json={'staff_identity_id': identity_id,'role':'staff','credential_delivery':'show_once'})
    assert dup.status_code == 409 and 'temporary_password' not in dup.json()


def test_inactive_unknown_and_collision_fail_closed(synthetic):  # noqa: F811
    client, factory = synthetic
    owner = login(client, 'test-owner', OWNER).json()
    inactive = add_identity(factory, 3, active=False)
    active = add_identity(factory, 4)
    assert client.post(PATH, headers=bearer(owner), json={'staff_identity_id': inactive,'role':'staff'}).status_code == 409
    for bad in [{'role':'owner'},{'role':'cashier'},{'role':'staff','breakfast_drinks':True},{'role':'staff','password':'not-permitted'}]:
        assert client.post(PATH, headers=bearer(owner), json={'staff_identity_id': active, **bad}).status_code == 422
    with factory() as db:
        db.add(User(username='SYNTH-4', full_name='Other fictional worker', role='staff', hashed_password='fixture-only'))
        db.commit()
    assert client.post(PATH, headers=bearer(owner), json={'staff_identity_id': active, 'role':'staff'}).status_code == 409


def test_link_failure_rolls_back_and_barista_respects_terminal_setting(synthetic, monkeypatch):  # noqa: F811
    client, factory = synthetic
    owner = login(client, 'test-owner', OWNER).json()
    active = add_identity(factory, 5)
    with factory() as db:
        db.add(SystemSetting(key='operational_role_access.barista', value_json='{"tickets":true,"terminal":false,"recipes":true}'))
        db.commit()
    original = auth.set_user_staff_link
    def fail(*a, **kw):
        raise ValueError('synthetic failure')
    monkeypatch.setattr(auth, 'set_user_staff_link', fail)
    assert client.post(PATH, headers=bearer(owner), json={'staff_identity_id': active,'role':'barista'}).status_code == 409
    with factory() as db:
        assert db.query(User).filter_by(username='synth-5').count() == 0
        assert db.query(PosUserStaffLink).filter_by(staff_identity_id=active).count() == 0
    monkeypatch.setattr(auth, 'set_user_staff_link', original)
    created = client.post(PATH, headers=bearer(owner), json={'staff_identity_id': active,'role':'barista'})
    assert created.status_code == 200, created.text
    with factory() as db:
        assert get_user_permission_keys(db, db.get(User, created.json()['id'])) == {'kitchen.view','recipes.view'}


def test_only_owner_may_enroll_and_kitchen_dual_has_no_cashier(synthetic):  # noqa: F811
    client, factory = synthetic
    owner = login(client, 'test-owner', OWNER).json()
    active = add_identity(factory, 6)
    with factory() as db:
        mgr = User(username='synthetic-limited-manager', role='manager', hashed_password=db.query(User).filter_by(username='test-owner').one().hashed_password)
        db.add(mgr)
        db.flush()
        manage = db.query(Permission).filter_by(key='users.manage').one()
        db.add(UserPermissionOverride(user_id=mgr.id, permission_id=manage.id, is_allowed=True))
        db.commit()
    manager = login(client, 'synthetic-limited-manager', OWNER).json()
    assert 'users.manage' in manager['user']['permissions']
    payload = {'staff_identity_id': active,'role':'kitchen','breakfast_drinks':True}
    assert client.post(PATH, headers=bearer(manager), json=payload).status_code == 403
    response = client.post(PATH, headers=bearer(owner), json=payload)
    assert response.status_code == 200, response.text
    with factory() as db:
        user = db.get(User, response.json()['id'])
        assert user.role == 'kitchen'
        assert get_user_permission_keys(db, user) == {'kitchen.view','recipes.view'}
        codes = {db.get(Role, r.role_id).code for r in db.query(UserRole).filter_by(user_id=user.id)}
        assert codes == {'kitchen','barista'}


def test_full_combined_and_barista_with_owner_settings_and_role_edit(synthetic):  # noqa: F811
    client, factory = synthetic
    owner = login(client, 'test-owner', OWNER).json()
    combined_id = add_identity(factory, 7)
    barista_id = add_identity(factory, 8)
    combined = client.post(PATH, headers=bearer(owner), json={'staff_identity_id': combined_id,'role':'kitchen_barista','credential_delivery':'show_once'})
    assert combined.status_code == 200, combined.text
    other = client.post(PATH, headers=bearer(owner), json={'staff_identity_id': barista_id,'role':'barista'})
    assert other.status_code == 200, other.text
    account = combined.json()
    uid = account['id']
    target = '/api/auth/users/' + str(uid) + '/work-role'
    with factory() as db:
        for i in (uid, other.json()['id']):
            permissions = get_user_permission_keys(db, db.get(User,i))
            assert {'pos.use','kitchen.view','recipes.view','cash.manage','orders.manage'} <= permissions
            assert not {'users.manage','roles.manage','settings.manage','room_charges.verify_booking','room_charges.post_settlement','*'} & permissions
        db.add(SystemSetting(key='operational_role_access.barista', value_json='{"tickets":true,"terminal":false,"recipes":true}'))
        db.commit()
        assert get_user_permission_keys(db, db.get(User,uid)) == {'kitchen.view','recipes.view'}
        setting = db.query(SystemSetting).filter_by(key='operational_role_access.barista').one()
        db.delete(setting)
        denied = db.query(Permission).filter_by(key='cash.manage').one()
        db.add(UserPermissionOverride(user_id=uid,permission_id=denied.id,is_allowed=False))
        db.commit()
        assert 'cash.manage' not in get_user_permission_keys(db,db.get(User,uid))
    creds = login(client, account['username'], account['temporary_password']).json()
    assert creds['user']['must_change_password']
    assert client.get('/api/catalog/items',headers=bearer(creds)).status_code == 428
    session = change(client,creds,account['temporary_password'],PERSONAL).json()
    assert 'pos.use' in session['user']['permissions']
    assert client.put(target,headers=bearer(session),json={'role':'kitchen_barista'}).status_code == 403
    assert client.put(target,headers=bearer(owner),json={'role':'owner'}).status_code == 422
    res = client.put(target,headers=bearer(owner),json={'role':'kitchen'})
    assert res.status_code == 200, res.text
    with factory() as db:
        assert db.get(User,uid).role == 'kitchen'
        assert get_user_permission_keys(db,db.get(User,uid)) == {'kitchen.view','recipes.view'}
        assert db.query(PosUserStaffLink).filter_by(user_id=uid,staff_identity_id=combined_id).count() == 1
    assert client.get('/api/auth/me',headers=bearer(session)).status_code == 401
    assert client.put(target,headers=bearer(owner),json={'role':'kitchen_barista'}).status_code == 200
    with factory() as db:
        assert 'pos.use' in get_user_permission_keys(db,db.get(User,uid))
        assert not db.get(User,uid).must_change_password


def test_work_role_settings_requires_owner_and_active_link(synthetic):  # noqa: F811
    client, factory = synthetic
    owner = login(client,'test-owner',OWNER).json()
    identity = add_identity(factory,9)
    enrolled = client.post(PATH,headers=bearer(owner),json={'staff_identity_id':identity,'role':'staff'}).json()
    url = '/api/auth/users/' + str(enrolled['id']) + '/work-role'
    with factory() as db:
        manager = User(username='synthetic-manager',role='manager',hashed_password=db.query(User).filter_by(username='test-owner').one().hashed_password)
        db.add(manager); db.flush()
        permission=db.query(Permission).filter_by(key='users.manage').one()
        db.add(UserPermissionOverride(user_id=manager.id,permission_id=permission.id,is_allowed=True))
        db.commit()
    manager=login(client,'synthetic-manager',OWNER).json()
    assert client.put(url,headers=bearer(manager),json={'role':'kitchen_barista'}).status_code == 403
    assert client.put('/api/auth/users/'+str(enrolled['id']),headers=bearer(manager),json={'role':'kitchen_barista'}).status_code == 403
    with factory() as db:
        db.get(StaffIdentity,identity).is_active=False
        db.commit()
    assert client.put(url,headers=bearer(owner),json={'role':'kitchen_barista'}).status_code == 409
