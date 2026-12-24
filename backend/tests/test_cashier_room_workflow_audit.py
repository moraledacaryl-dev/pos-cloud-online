from app.models.entities import Permission, User, UserPermissionOverride, RoomChargePosting, PosOrderPayment
from app.services.auth_service import hash_password
from tests.test_discount_approval_wire_payload import seed_order_context, browser_payload
from tests.test_staff_password_change import OWNER, bearer, login
from tests.test_staff_password_change import synthetic as _synthetic_fixture
synthetic = _synthetic_fixture
BOOKINGS = '/api/room-charges/in-house-bookings'

def test_verified_room_charge_requires_independent_authorization_and_identity(synthetic):
    client, factory, cashier, item, sid = seed_order_context(synthetic)
    assert client.get('/api/auth/me',headers=cashier).json()['role']=='cashier'
    owner = bearer(login(client,'test-owner',OWNER).json())
    with factory() as db:
        for username, role in [('audit-manager','manager'), ('audit-reception','cashier')]:
            user=User(username=username, role=role, full_name=username, is_active=True, hashed_password=hash_password(OWNER))
            db.add(user); db.flush()
            if username=='audit-reception':
                for key in ['room_charges.verify_booking','room_charges.post_settlement']:
                    permission=db.query(Permission).filter_by(key=key).one()
                    db.add(UserPermissionOverride(user_id=user.id,permission_id=permission.id,is_allowed=True))
        db.commit()
    manager=bearer(login(client,'audit-manager',OWNER).json())
    reception=bearer(login(client,'audit-reception',OWNER).json())
    booking={'stay_date':'2026-12-24','room_number':'302','guest_label':'Demo Guest','booking_status':'in_house','source':'manual_snapshot','beds24_booking_id':'TEST-302'}
    assert client.post(BOOKINGS,headers=cashier,json=booking).status_code==403
    created=client.post(BOOKINGS,headers=reception,json=booking)
    assert created.status_code==200,created.text
    snap=created.json()['id']
    assert client.put(f'{BOOKINGS}/{snap}',headers=cashier,json={'guest_label':'Wrong Guest'}).status_code==403
    assert client.put(f'{BOOKINGS}/{snap}',headers=reception,json={'notes':'Verified against fictional reception register'}).status_code==200
    assert client.get(BOOKINGS,headers=cashier).status_code==200
    assert client.post(BOOKINGS,headers=manager,json={**booking,'room_number':'303','beds24_booking_id':'TEST-303'}).status_code==200

    def order(actor=cashier):
        draft=browser_payload(item,sid)
        draft['lines'][0]['discount_amount']=0
        result=client.post('/api/orders',headers=actor,json=draft)
        assert result.status_code==200,result.text
        return result.json()['id']
    def pay(oid, actor, **fields):
        return client.post(f'/api/orders/{oid}/pay',headers=actor,json={'payments':[{'tender_type':'room_charge','amount_applied':135,**fields}]})
    oid=order()
    assert pay(oid,cashier,room_charge_room_number='999',room_charge_guest_label='Fake Guest').status_code==400
    assert pay(oid,cashier,room_charge_booking_snapshot_id=snap,room_charge_room_number='999').status_code==400
    assert pay(oid,cashier,room_charge_booking_snapshot_id=snap,room_charge_guest_label='Wrong Guest').status_code==400
    assert pay(oid,cashier,room_charge_booking_snapshot_id=snap,room_charge_beds24_booking_id='Fake').status_code==400
    assert pay(oid,cashier,room_charge_booking_snapshot_id=snap,room_charge_booking_date='2026-12-23').status_code==400
    assert client.put(f'{BOOKINGS}/{snap}',headers=reception,json={'booking_status':'checked_out'}).status_code==200
    assert pay(oid,cashier,room_charge_booking_snapshot_id=snap).status_code==400
    assert client.put(f'{BOOKINGS}/{snap}',headers=reception,json={'booking_status':'in_house','stay_date':'2026-12-23'}).status_code==200
    assert pay(oid,cashier,room_charge_booking_snapshot_id=snap).status_code==400
    assert client.put(f'{BOOKINGS}/{snap}',headers=reception,json={'stay_date':'2026-12-24'}).status_code==200
    with factory() as db: assert db.query(PosOrderPayment).count()==0
    paid=pay(oid,cashier,room_charge_booking_snapshot_id=snap,room_charge_room_number='302',room_charge_guest_label='Demo Guest')
    assert paid.status_code==200,paid.text
    assert paid.json()['status']=='folio_pending'
    assert float(paid.json()['paid_amount'])==0
    with factory() as db:
        posting=db.query(RoomChargePosting).filter_by(order_id=oid).one()
        assert posting.room_number=='302' and posting.guest_label=='Demo Guest' and posting.beds24_booking_id=='TEST-302'
        posting_id=posting.id
    status_url=f'/api/room-charges/{posting_id}/status'
    assert client.post(status_url,headers=cashier,json={'posting_status':'posted_to_beds24','beds24_posting_reference':'FAKE'}).status_code==403
    assert client.post(status_url,headers=reception,json={'posting_status':'posted_to_beds24'}).status_code==400
    posted=client.post(status_url,headers=reception,json={'posting_status':'posted_to_beds24','beds24_posting_reference':'PMS-TEST-42'})
    assert posted.status_code==200,posted.text
    assert posted.json()['posting_status']=='posted_to_beds24'
    assert not posted.json()['payment_date']
    assert client.post(status_url,headers=cashier,json={'posting_status':'settled_at_frontdesk','payment_date':'2026-12-24','note':'fake'}).status_code==403
    assert client.post(status_url,headers=reception,json={'posting_status':'settled_at_frontdesk'}).status_code==400
    assert client.post(status_url,headers=reception,json={'posting_status':'settled_at_frontdesk','payment_date':'2026-12-24'}).status_code==400
    settled=client.post(status_url,headers=reception,json={'posting_status':'settled_at_frontdesk','payment_date':'2026-12-24','note':'Sample payment receipt ACCT-TEST-42'})
    assert settled.status_code==200,settled.text
    assert settled.json()['posting_status']=='settled_at_frontdesk'
    assert settled.json()['payment_date']=='2026-12-24'
    mid=order(manager)
    manual={'room_charge_room_number':'404','room_charge_guest_label':'Manual Demo Guest','room_charge_booking_date':'2026-12-24'}
    assert pay(mid,manager,**manual).status_code==400
    manager_paid=pay(mid,manager,**manual,room_charge_note='Sample Reception staff confirmed source log 42')
    assert manager_paid.status_code==200,manager_paid.text
    assert manager_paid.json()['status']=='folio_pending'

    # Room-charge restrictions never block an ordinary cash sale.
    cash_id=order()
    cash=client.post(f'/api/orders/{cash_id}/pay',headers=cashier,json={'payments':[{'tender_type':'cash','amount_applied':135,'amount_received':135}]})
    assert cash.status_code==200,cash.text
    assert cash.json()['status']=='paid'
