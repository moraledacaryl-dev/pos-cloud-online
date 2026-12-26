from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import reception_summary as rs

KEY = 'a4b8c2d6e1f5a9b3c7d2e6f1a5b9c3d7'


def test_pending_choice_summary_is_not_entitlement_or_live_service(monkeypatch):
    app = FastAPI()
    app.include_router(rs.router, prefix='/api/kitchen')
    monkeypatch.setenv('POS_RECEPTION_SUMMARY_ENABLED', 'true')
    monkeypatch.setenv('POS_RECEPTION_SUMMARY_KEY', KEY)
    monkeypatch.setenv('POS_RECEPTION_BREAKFAST_PLANS_ENABLED', 'true')
    monkeypatch.setenv('POS_BREAKFAST_PRESELECTION_ENABLED', 'true')
    monkeypatch.setenv('POS_BREAKFAST_DRINK_STATION', 'cafe')
    monkeypatch.setattr(rs, 'today_iso', lambda: '2026-12-26')
    calls = []
    def plans(path):
        calls.append(path)
        if path.endswith('2026-12-26'):
            return [{'id': 1, 'guest_slot': 1, 'catalog_item_id': 2, 'meal_name': 'Synthetic pancakes',
                     'drink_choice': 'sikwate', 'status': 'planned', 'note': 'private guest note'}]
        return []
    monkeypatch.setattr(rs, 'breakfast_call', plans)
    path = '/api/kitchen/operations-breakfast-plans'
    auth = {'X-POS-Reception-Key': KEY}
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        assert client.get(path).status_code == 401
        monkeypatch.setenv('POS_RECEPTION_BREAKFAST_PLANS_ENABLED', 'false')
        assert client.get(path, headers=auth).json()['days'] == [
            {'state': 'disabled', 'service_date': '2026-12-26'}, {'state': 'disabled', 'service_date': '2026-12-27'}]
        assert calls == []
        monkeypatch.setenv('POS_RECEPTION_BREAKFAST_PLANS_ENABLED', 'true')
        response = client.get(path, headers=auth)
        assert response.status_code == 200
        assert response.headers['Cache-Control'] == 'no-store'
        assert calls == ['plans/2026-12-26', 'plans/2026-12-27']
        value = response.json()
        assert value['scope'] == 'eligible_unreserved_planned_slots_only'
        assert value['days'] == [
            {'state': 'available', 'service_date': '2026-12-26', 'pending_planned_slots': 1, 'drink_choices': {'brewed_coffee': 0, 'sikwate': 1}},
            {'state': 'available', 'service_date': '2026-12-27', 'pending_planned_slots': 0, 'drink_choices': {'brewed_coffee': 0, 'sikwate': 0}},
        ]
        assert 'private' not in response.text and 'guest_slot' not in response.text and 'catalog_item_id' not in response.text
        def partial(path):
            if path.endswith('2026-12-26'):
                raise rs.BreakfastUnavailable('offline')
            return [{'id': 2, 'guest_slot': 1, 'catalog_item_id': 2, 'meal_name': 'Synthetic pancakes',
                     'drink_choice': 'brewed_coffee', 'status': 'planned'}]
        monkeypatch.setattr(rs, 'breakfast_call', partial)
        result = client.get(path, headers=auth).json()['days']
        assert result[0] == {'state': 'unavailable', 'service_date': '2026-12-26'}
        assert result[1]['pending_planned_slots'] == 1
        monkeypatch.setattr(rs, 'breakfast_call', lambda path: [
            {'id': 22, 'guest_slot': 1, 'catalog_item_id': 2, 'meal_name': 'Synthetic pancakes',
             'drink_choice': 'sikwate', 'status': 'ticketed'}])
        assert all(d['state'] == 'unavailable' for d in client.get(path, headers=auth).json()['days'])
