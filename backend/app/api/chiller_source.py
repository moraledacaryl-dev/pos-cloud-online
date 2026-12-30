"""Isolated POS-to-Accounting Chiller settlement handoff, never a public report."""
import hmac
import os
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.settings import looks_like_placeholder_secret, settings
from app.db.database import get_db
from app.services.category_sales_evidence import read_pos_day

router = APIRouter()
PROPERTY = '253718'
ZONE = ZoneInfo('Asia/Manila')
KEY_NAME = 'POS_CHILLER_MANIFEST_KEY'


def unavailable(status):
    return JSONResponse({'detail': 'Chiller source unavailable'}, status_code=status,
                        headers={'Cache-Control': 'private, no-store'})


def source_key():
    key = os.getenv(KEY_NAME, '').strip()
    others = {str(getattr(settings, name, '') or '').strip() for name in (
        'secret_key', 'accounting_integration_secret', 'integration_api_key',
        'inventory_integration_token', 'operations_integration_key', 'staff_integration_key',
        'development_admin_password',
    )}
    # Include other local integration secrets, including future named source keys.
    others.update(v.strip() for name, v in os.environ.items()
                  if name != KEY_NAME and name.endswith(('_KEY', '_SECRET', '_TOKEN', '_PASSWORD')))
    if (not re.fullmatch(r'[!-~]{32,256}', key) or len(set(key)) < 12
            or looks_like_placeholder_secret(key) or key in others):
        raise ValueError('Unavailable source credential')
    return key


@router.get('/chiller-settlement-candidates', include_in_schema=False)
def chiller_candidates(request: Request, db: Session = Depends(get_db)):
    # Only a direct local service port is eligible. The public reverse proxy
    # also originates on loopback, so forwarded headers are always denied.
    if (request.client is None or request.client.host not in {'127.0.0.1', '::1'}
            or any(request.headers.get(h, '').strip() for h in ('x-forwarded-for', 'forwarded', 'x-real-ip'))
            or request.url.query):
        return unavailable(404)
    if (os.getenv('POS_CHILLER_SOURCE_ENABLED') != 'true'
            or os.getenv('POS_CATEGORY_EVIDENCE_ENABLED') != 'true'):
        return unavailable(404)
    revision, pin = os.getenv('POS_CHILLER_SOURCE_MAPPING_REVISION', ''), os.getenv('POS_CATEGORY_MAP_SHA256', '')
    if (os.getenv('POS_CHILLER_SOURCE_PROPERTY_ID') != PROPERTY
            or not re.fullmatch(r'[a-zA-Z0-9._-]{1,64}', revision)
            or not re.fullmatch(r'[0-9a-f]{64}', pin)):
        return unavailable(503)
    try:
        expected = source_key()
        supplied = request.headers.getlist('x-pos-chiller-manifest-key')
        if len(supplied) != 1 or not supplied[0].isascii() or not hmac.compare_digest(supplied[0], expected):
            return unavailable(401)
        day = datetime.now(timezone.utc).astimezone(ZONE).date()
        result = read_pos_day(db, day, settlement_candidates=True)
        if (not isinstance(result, dict) or result.get('mapping_revision') != revision
                or result.get('mapping_sha256') != pin or result.get('sale_day') != day.isoformat()
                or result.get('coverage') != 'pos_chiller_settlement_candidates'
                or day != datetime.now(timezone.utc).astimezone(ZONE).date()):
            return unavailable(503)
        return JSONResponse({'property_id': PROPERTY, 'candidates': result},
                            headers={'Cache-Control': 'private, no-store'})
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, SQLAlchemyError):
        return unavailable(503)
