from urllib.parse import quote

import httpx
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session, joinedload

from app.core.settings import settings
from app.models.entities import PosOrderLine
from app.services.pos_service import normalize_kds_station


class InventoryTicketRecipe(BaseModel):
    recipe_version: str
    service_ingredients: str
    service_steps: str
    prep_ingredients: str | None = None
    prep_steps: str | None = None
    prep_yield: str | None = None


async def get_ticket_recipe(db: Session, line_id: int, *, allowed_stations: frozenset[str] | None = None):
    line = db.query(PosOrderLine).options(
        joinedload(PosOrderLine.catalog_item), joinedload(PosOrderLine.order),
    ).filter(PosOrderLine.id == line_id).first()
    if allowed_stations is not None and (not line or normalize_kds_station(line.prep_station) not in allowed_stations):
        return None
    if (not line or not line.catalog_item or not line.order
            or line.order.status in {'voided', 'cancelled'} or line.kitchen_status in {'voided', 'cancelled'} or line.order.kitchen_status in {'voided', 'cancelled'}):
        return None
    item = line.catalog_item
    variant_id, sku = item.inventory_variant_id, item.sku_code
    if not variant_id or not sku or line.external_sku_id != item.external_sku_id:
        return {'availability': 'unlinked'}
    base = (settings.inventory_api_base or '').strip().rstrip('/')
    token = (settings.inventory_integration_token or '').strip()
    # Recipe reads don't enable or depend on POS stock posting.
    if not base or not token:
        return {'availability': 'unavailable'}
    try:
        async with httpx.AsyncClient(timeout=3, follow_redirects=False) as client:
            response = await client.get(
                base + '/integrations/pos/kitchen-recipes/' + quote(variant_id, safe=''),
                params={'sku': sku}, headers={'Accept': 'application/json', 'X-Integration-Token': token},
            )
            response.raise_for_status()
            data = response.json()
        if isinstance(data, dict) and data.get('availability') == 'unlinked':
            return {'availability': 'unlinked'}
        if isinstance(data, dict) and data.get('availability') == 'available':
            recipe = InventoryTicketRecipe.model_validate(data)
            if recipe.service_steps.strip() and recipe.service_ingredients.strip():
                return {'availability': 'available', **recipe.model_dump()}
    except (ValueError, ValidationError, httpx.HTTPError):
        pass
    return {'availability': 'unavailable'}
