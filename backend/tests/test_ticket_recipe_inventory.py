import asyncio
from types import SimpleNamespace

import httpx

from app.services import ticket_recipe_service as service


def test_reads_exact_variant_with_stock_posting_off(monkeypatch):
    item = SimpleNamespace(inventory_variant_id="variant-regular", sku_code="SKU-REG", external_sku_id=20)
    order = SimpleNamespace(status="paid", kitchen_status="queued")
    line = SimpleNamespace(catalog_item=item, order=order, kitchen_status="queued", external_sku_id=20)
    query = SimpleNamespace()
    query.options = query.filter = lambda *_: query
    query.first = lambda: line
    db = SimpleNamespace(query=lambda *_: query)
    monkeypatch.setattr(service.settings, "inventory_api_base", "https://inventory.example/api/v1")
    monkeypatch.setattr(service.settings, "inventory_integration_token", "synthetic-token")
    monkeypatch.setattr(service.settings, "inventory_integration_enabled", False)
    calls = []

    def feed(request):
        calls.append((request.method, request.url.path, request.url.params["sku"]))
        return httpx.Response(200, json={"availability": "available", "recipe_version": "Demo",
                                         "service_steps": "Cook.", "service_ingredients": "Sauce | 1 portion",
                                         "prep_steps": "Batch method.", "prep_ingredients": "Cream | 2 L",
                                         "prep_yield": "10 portions", "internal_cost": "omit"})

    client = httpx.AsyncClient
    monkeypatch.setattr(service.httpx, "AsyncClient",
                        lambda **kw: client(transport=httpx.MockTransport(feed), **kw))
    result = asyncio.run(service.get_ticket_recipe(db, 1))
    assert result["service_ingredients"] == "Sauce | 1 portion"
    assert result["prep_yield"] == "10 portions"
    assert "internal_cost" not in result
    assert calls == [("GET", "/api/v1/integrations/pos/kitchen-recipes/variant-regular", "SKU-REG")]
    line.external_sku_id = 21
    assert asyncio.run(service.get_ticket_recipe(db, 1)) == {"availability": "unlinked"}
    assert len(calls) == 1
    order.status = "voided"
    assert asyncio.run(service.get_ticket_recipe(db, 1)) is None
