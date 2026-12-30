"""Exercise the actual room-charge sender's review-only wire contract."""
import asyncio
import json

import httpx
import pytest

from app.services.sync_service import (
    _push_payment_collection,
    _push_payment_refund,
    _push_room_charge_request,
)


BASE = 'https://accounting.example/api'
REVIEW = '/integrations/pos-review/room-charge'


def original():
    return {
        'order': {'order_no': 'FICT-ROOM-100'},
        'room_charge_posting': {
            'id': 55, 'posting_uuid': '00000000-0000-4000-8000-000000000055',
            'charge_amount': 780, 'guest_label': 'Fictional Guest',
            'room_number': 'FICT-A', 'service_type': 'restaurant',
            'service_date': '2026-07-16',
        },
    }


def reversal():
    raw = original()
    raw['room_charge_posting'].update(
        id=56, posting_uuid='00000000-0000-4000-8000-000000000056', charge_amount=-780,
    )
    raw.update(reverses_source_type='pos_room_charge', reverses_source_id=55)
    return raw


def expected(reversed=False):
    return {
        'source_type': 'pos_room_charge_reversal' if reversed else 'pos_room_charge',
        'source_id': 56 if reversed else 55,
        'counterparty_name': 'Fictional Guest',
        'receivable_type': 'guest_balance',
        'transaction_date': '2026-07-16',
        'gross_amount': -780 if reversed else 780,
        'external_source': 'dedicated_pos_cloud',
        'external_id': 'room-charge:00000000-0000-4000-8000-000000000056' if reversed else 'room-charge:00000000-0000-4000-8000-000000000055',
        'posting_uuid': '00000000-0000-4000-8000-000000000056' if reversed else '00000000-0000-4000-8000-000000000055',
        'order_no': 'FICT-ROOM-100',
        'room_number': 'FICT-A',
        'service_type': 'restaurant',
        'reverses_source_type': 'pos_room_charge' if reversed else None,
        'reverses_source_id': 55 if reversed else None,
    }


def transmit(config, payload, *, copies=1):
    calls = []

    async def execute():
        async def handler(request):
            calls.append((request.method, str(request.url), json.loads(request.content)))
            return httpx.Response(200, json={'status': 'ready_for_review', 'id': 123})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            for _ in range(copies):
                result = await _push_room_charge_request(client, BASE, config, payload)
                assert result.json()['status'] == 'ready_for_review'

    asyncio.run(execute())
    return calls


@pytest.mark.parametrize('config', [
    {},
    {'current_erp_pos_room_charge_path': None},
    {'current_erp_pos_room_charge_path': ''},
    {'current_erp_pos_room_charge_path': '  '},
    {'current_erp_receivables_path': '/receivables'},
    {'current_erp_receivables_path': REVIEW},
])
def test_implicit_room_charge_route_targets_real_accounting_review(config):
    assert transmit(config, original(), copies=2) == [
        ('POST', BASE + REVIEW, expected()),
        ('POST', BASE + REVIEW, expected()),
    ]


def test_reversal_preserves_signed_amount_original_source_and_retry_identity():
    assert transmit({}, reversal(), copies=2) == [
        ('POST', BASE + REVIEW, expected(True)),
        ('POST', BASE + REVIEW, expected(True)),
    ]


def test_explicit_custom_route_keeps_identical_wire_contract():
    custom = '/approved-custom-room-charge-review'
    assert transmit({'current_erp_pos_room_charge_path': custom}, reversal()) == [
        ('POST', BASE + custom, expected(True)),
    ]


def test_legacy_posting_without_uuid_keeps_its_existing_retry_key():
    payload = original()
    payload['room_charge_posting'].pop('posting_uuid')
    wire = expected()
    wire.update(posting_uuid=None, external_id='room-charge:55')
    assert transmit({}, payload, copies=2) == [('POST', BASE + REVIEW, wire)] * 2


def test_room_charge_collection_and_refund_are_not_duplicate_cash_events():
    async def execute():
        async def reject(_request):
            pytest.fail('Room-charge tender must not be sent as a cash event')

        async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as client:
            payment = {'payment': {'tender_type': 'room_charge', 'amount': 780}}
            assert await _push_payment_collection(client, BASE, {}, payment) is None
            assert await _push_payment_refund(client, BASE, {}, payment) is None

    asyncio.run(execute())
