from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import Enum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.json_utils import json_dumps
from app.core.settings import settings
from app.models.entities import (
    CashMovement,
    CatalogItem,
    InHouseBookingSnapshot,
    Outlet,
    PosOrder,
    PosOrderLine,
    PosOrderPayment,
    Refund,
    RefundLine,
    RefundPayment,
    Register,
    RegisterSession,
    RoomChargePosting,
    SyncOutboxEvent,
    SystemSetting,
    User,
)
from app.schemas.common import (
    CashMovementCreate,
    CatalogItemCreate,
    CatalogItemUpdate,
    InHouseBookingSnapshotCreate,
    InHouseBookingSnapshotUpdate,
    OrderCreate,
    OrderPayPayload,
    OrderUpdate,
    OutletCreate,
    OutletUpdate,
    RefundCreate,
    RegisterCreate,
    RegisterSessionClose,
    RegisterSessionOpen,
    RegisterSessionReopen,
    RegisterUpdate,
    RoomChargePostingStatusUpdate,
)
from app.services import booking_provider_identity, manual_room_posting_assertion, register_close_evidence
from app.services.approval_service import create_manager_approval
from app.services.audit_service import write_audit_log
from app.services.financial_precision import (
    MONEY_QUANTUM,
    QUANTITY_QUANTUM,
    _money,
    _quantity,
    _validated_money,
    _validated_quantity,
    _validated_rate,
)
from app.services.financial_precision import (
    _decimal as _decimal,
)
from app.services.kds_stream import publish_kds_event
from app.services import modifier_evidence
from app.services.order_pricing_domain import is_breakfast_catalog_item, validated_modifier_total
from app.services.order_state_policy import assert_order_action
from app.services.payment_control_policy import validate_payment_control
from app.services.permission_service import get_user_permission_keys
from app.services.refund_domain import allocate_refund_tenders, prepare_refund_line_plan
from app.services.reporting_service import build_dashboard_summary

logger = logging.getLogger(__name__)

# Re-exported precision helpers preserve existing service consumers and call sites.


def _validated_catalog_financials(catalog: CatalogItem) -> tuple[Decimal, Decimal, Decimal]:
    label = catalog.display_name or catalog.menu_item_name or 'Catalog item'
    price = _validated_money(catalog.price, f'{label} price')
    tax_rate = _validated_rate(catalog.tax_rate, f'{label} tax rate')
    service_rate = _validated_rate(catalog.service_charge_rate, f'{label} service charge rate')
    return price, tax_rate, service_rate


LEGACY_ACCOUNTING_ROOT_API = 'https://hiddenoasis.app/api'
ACCOUNTING_SUBDOMAIN_API = 'https://accounting.hiddenoasis.app/api'

TENDER_TYPES = ['cash', 'gcash', 'card', 'bank_transfer', 'room_charge', 'mixed']
IMMEDIATE_SETTLEMENT_TENDERS = {'cash', 'gcash', 'card', 'bank_transfer'}
FOLIO_PENDING_TENDERS = {'room_charge'}
ACTIVE_TABLE_ORDER_STATUSES = {'draft', 'held', 'open', 'sent', 'served', 'unpaid'}
INACTIVE_TABLE_ORDER_STATUSES = {'paid', 'voided', 'cancelled', 'refunded', 'merged', 'closed', 'folio_pending'}
KDS_STATION_ALIASES = {
    '': 'kitchen',
    'restaurant': 'kitchen',
    'resto': 'kitchen',
    'breakfast': 'kitchen',
    'food': 'kitchen',
    'f&b': 'kitchen',
    'fnb': 'kitchen',
    'kitchen': 'kitchen',
    'cafe': 'cafe',
    'café': 'cafe',
    'coffee': 'cafe',
    'bar': 'bar',
    'expo': 'expo',
    'pass': 'expo',
}
KDS_STATION_FILTER_ALIASES = {
    'kitchen': {'kitchen', 'restaurant', 'resto', 'breakfast', 'food', 'f&b', 'fnb', '', None},
    'cafe': {'cafe', 'café', 'coffee'},
    'bar': {'bar'},
}
TENDER_SETTLEMENT_META = {
    'cash': {
        'destination': 'drawer_account',
        'destination_label': 'Drawer Account',
        'settlement_state': 'settled',
        'requires_account': True,
        'validation_error': 'Cash tender requires a mapped drawer account on the register.',
    },
    'gcash': {
        'destination': 'gcash_receiving_account',
        'destination_label': 'GCash Receiving Account',
        'settlement_state': 'settled',
        'requires_account': True,
        'validation_error': 'GCash tender requires a mapped GCash receiving account.',
    },
    'card': {
        'destination': 'card_clearing_account',
        'destination_label': 'Card Clearing Account',
        'settlement_state': 'settled',
        'requires_account': True,
        'validation_error': 'Card tender requires a mapped card clearing account.',
    },
    'bank_transfer': {
        'destination': 'bank_account_or_clearing',
        'destination_label': 'Bank Account / Clearing',
        'settlement_state': 'settled',
        'requires_account': True,
        'validation_error': 'Bank transfer tender requires a mapped bank account or bank clearing account.',
    },
    'room_charge': {
        'destination': 'folio_pending',
        'destination_label': 'Pending Folio Post',
        'settlement_state': 'pending_folio_post',
        'requires_account': False,
        'validation_error': None,
    },
}
CASH_EVENT_TYPES_IN = {'opening_float', 'cash_sale', 'paid_in', 'float_addition'}
CASH_EVENT_TYPES_OUT = {'paid_out', 'refund', 'safe_drop', 'owner_withdrawal', 'adjustment_out'}


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def utc_iso(value: datetime | None) -> str | None:
    """Serialize database timestamps as unambiguous UTC for browser clients."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    else:
        value = value.astimezone(UTC)
    return value.isoformat().replace('+00:00', 'Z')


def parse_utc_iso(value: str | None) -> datetime | None:
    """Parse current or legacy naive ISO timestamps as UTC-aware values."""
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def business_now() -> datetime:
    try:
        return datetime.now(ZoneInfo(settings.business_timezone))
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning('Invalid business timezone %s; falling back to UTC.', settings.business_timezone)
        return datetime.now(UTC)


def today_iso() -> str:
    return business_now().date().isoformat()


def _actor_username(db: Session, user_id: int | None) -> str | None:
    if not user_id:
        return None
    user = db.get(User, int(user_id))
    return user.username if user else None


def _audit_event(db: Session, *, action: str, entity_type: str, entity_id: int | str | None = None, user_id: int | None = None, details: dict | list | None = None, commit: bool = True):
    try:
        write_audit_log(db, action=action, entity_type=entity_type, entity_id=entity_id, actor_user_id=user_id, actor_username=_actor_username(db, user_id), details=details or {}, commit=commit)
    except Exception:
        logger.exception('Failed to write audit event action=%s entity_type=%s entity_id=%s', action, entity_type, entity_id)


def _record_approval(db: Session, *, approval_type: str, entity_type: str, entity_id: int | str | None = None, requested_by_user_id: int | None = None, approved_by_user_id: int | None = None, requested_reason: str | None = None, decision_note: str | None = None, request_details: dict | list | None = None, required: bool = False, commit: bool = True):
    try:
        approval = create_manager_approval(db, approval_type=approval_type, entity_type=entity_type, entity_id=entity_id, requested_by_user_id=requested_by_user_id, approved_by_user_id=approved_by_user_id, requested_reason=requested_reason, decision_note=decision_note, request_details=request_details, commit=commit)
        if required and approval.get('status') != 'approved':
            raise ValueError('Manager approval is required before this action can be completed.')
        return approval
    except Exception as exc:
        logger.exception('Failed to record manager approval approval_type=%s entity_type=%s entity_id=%s', approval_type, entity_type, entity_id)
        if required:
            raise ValueError('Manager approval could not be recorded. Please retry.') from exc
        return None


def _run_async(coro):
    try:
        asyncio.run(coro)
    except RuntimeError:
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(coro)
        finally:
            loop.close()


def _publish_kds_refresh(stations: list[str] | None = None, reason: str = 'refresh', payload: dict | None = None):
    try:
        _run_async(publish_kds_event(reason, payload or {}, stations=stations or []))
    except Exception:
        pass


def publish_order_kds_refresh(order: dict):
    """Notify kitchen clients only after the caller commits payment settlement.

    Use the already-serialized order to avoid a post-commit database read
    that could make a successfully-paid checkout appear unsuccessful.
    """
    stations = list(dict.fromkeys(
        normalize_kds_station(line.get('prep_station'))
        for line in (order.get('lines') or [])
    ))
    _publish_kds_refresh(
        stations,
        reason='ticket_finalized',
        payload={'order_id': order['id'], 'order_no': order.get('order_no'), 'status': order.get('status')},
    )


def publish_void_kds_refresh(order: dict):
    """Notify kitchen clients after the void and its cash reversals commit."""
    stations = list(dict.fromkeys(
        normalize_kds_station(line.get('prep_station'))
        for line in (order.get('lines') or [])
    ))
    _publish_kds_refresh(
        stations,
        reason='ticket_cancelled',
        payload={'order_id': order['id'], 'order_no': order.get('order_no'), 'status': order.get('status')},
    )


def publish_refund_kds_refresh(db: Session, order_id: int, refund_id: int | str):
    """Notify kitchen clients after the calling refund transaction commits."""
    order = db.get(PosOrder, int(order_id))
    if order:
        _publish_kds_refresh(
            _order_stations(order),
            reason='ticket_cancelled',
            payload={'order_id': order.id, 'order_no': order.order_no, 'refund_id': refund_id},
        )


def normalize_kds_station(value: str | None) -> str:
    raw = str(value or '').strip().lower()
    return KDS_STATION_ALIASES.get(raw, raw or 'kitchen')


def _order_stations(order: PosOrder | None) -> list[str]:
    if not order:
        return []
    stations = []
    for line in (order.lines or []):
        station = normalize_kds_station(line.prep_station)
        if station not in stations:
            stations.append(station)
    return stations


def _normalize_tender_type(value: str | None) -> str:
    return str(value or '').strip().lower()


def _tender_meta(tender_type: str | None) -> dict:
    tender = _normalize_tender_type(tender_type)
    return TENDER_SETTLEMENT_META.get(tender, {
        'destination': tender or 'unmapped',
        'destination_label': tender.replace('_', ' ').title() if tender else 'Unmapped',
        'settlement_state': 'settled',
        'requires_account': False,
        'validation_error': None,
    })


def _payment_settlement_snapshot(payment: PosOrderPayment) -> dict:
    meta = _tender_meta(payment.tender_type)
    return {
        'destination': meta['destination'],
        'destination_label': meta['destination_label'],
        'settlement_state': meta['settlement_state'],
        'requires_account': bool(meta['requires_account']),
        'is_immediate_settlement': _normalize_tender_type(payment.tender_type) in IMMEDIATE_SETTLEMENT_TENDERS,
        'is_folio_pending': _normalize_tender_type(payment.tender_type) in FOLIO_PENDING_TENDERS,
    }


def _order_settlement_totals(row: PosOrder) -> tuple[Decimal, Decimal]:
    immediate_amount = Decimal('0')
    folio_pending_amount = Decimal('0')
    for payment in (row.payments or []):
        amount = _money(payment.amount_applied)
        tender = _normalize_tender_type(payment.tender_type)
        if tender in FOLIO_PENDING_TENDERS:
            folio_pending_amount += amount
        else:
            immediate_amount += amount
    return _money(immediate_amount), _money(folio_pending_amount)


def _order_settlement_state(row: PosOrder) -> str:
    immediate_amount, folio_pending_amount = _order_settlement_totals(row)
    total_amount = _money(row.total_amount)
    covered_amount = _money(immediate_amount + folio_pending_amount)
    if total_amount <= 0 and covered_amount <= 0:
        return 'included_breakfast' if row.breakfast_reservation_id and row.status=='paid' else 'unpaid'
    if folio_pending_amount > Decimal('0.009') and immediate_amount > Decimal('0.009'):
        return 'mixed_with_folio_pending'
    if folio_pending_amount > Decimal('0.009'):
        return 'folio_pending'
    if covered_amount > Decimal('0.009'):
        return 'settled'
    return 'unpaid'



ROOM_CHARGE_STATUSES = {
    'pending_selection',
    'pending_frontdesk_post',
    'posted_to_beds24',
    'rejected',
    'disputed',
    'settled_at_frontdesk',
    'written_off',
    'cancelled',
}
ALLOWED_ROOM_CHARGE_TRANSITIONS = {
    'pending_selection': {'pending_frontdesk_post', 'posted_to_beds24', 'rejected', 'disputed', 'cancelled'},
    'pending_frontdesk_post': {'posted_to_beds24', 'rejected', 'disputed', 'cancelled'},
    'posted_to_beds24': {'settled_at_frontdesk', 'disputed', 'written_off'},
    'disputed': {'settled_at_frontdesk', 'rejected', 'written_off'},
    'settled_at_frontdesk': set(),
    'written_off': set(),
    'rejected': set(),
    'cancelled': set(),
}
ROOM_CHARGE_SERVICE_TYPES = {'room_service', 'signed_from_cafe'}
ROOM_CHARGE_ORDER_SOURCES = {'cafe', 'room_service', 'restaurant'}


def _clean_text(value: str | None) -> str | None:
    text = str(value or '').strip()
    return text or None


def _room_charge_status_label(value: str | None) -> str:
    if value == 'posted_to_beds24':
        return 'Manually Marked Posted'
    return str(value or 'pending_frontdesk_post').replace('_', ' ').title()

def _infer_room_number(*values) -> str | None:
    for value in values:
        text = _clean_text(value)
        if not text:
            continue
        match = re.search(r'(?:room|rm)[^0-9]{0,3}(\d{1,4}[A-Za-z]?)', text, flags=re.I)
        if match:
            return match.group(1)
        if re.fullmatch(r'\d{1,4}[A-Za-z]?', text):
            return text
    return None


def _serialize_in_house_booking_snapshot(row: InHouseBookingSnapshot) -> dict:
    return {
        'id': row.id,
        'stay_date': row.stay_date,
        'room_number': row.room_number,
        'guest_name': row.guest_name,
        'guest_label': row.guest_label or row.guest_name or row.room_number,
        'arrival_date': row.arrival_date,
        'departure_date': row.departure_date,
        'booking_status': row.booking_status,
        'beds24_booking_id': row.beds24_booking_id,
        'provider_identity': booking_provider_identity.public_snapshot_identity(row),
        'source': row.source,
        'is_active': bool(row.is_active),
        'notes': row.notes,
        'created_at': utc_iso(row.created_at),
        'updated_at': utc_iso(row.updated_at),
    }


def _serialize_room_charge_posting(row: RoomChargePosting) -> dict:
    return {
        'id': row.id,
        'posting_uuid': row.posting_uuid,
        'order_id': row.order_id,
        'order_no': row.order.order_no if row.order else None,
        'order_payment_id': row.order_payment_id,
        'booking_snapshot_id': row.booking_snapshot_id,
        'booking_date': row.booking_date,
        'service_date': row.service_date,
        'service_time': row.service_time,
        'room_number': row.room_number,
        'guest_label': row.guest_label,
        'beds24_booking_id': row.beds24_booking_id,
        'order_source': row.order_source,
        'service_type': row.service_type,
        'charge_amount': row.charge_amount,
        'posting_status': row.posting_status,
        'posting_status_label': _room_charge_status_label(row.posting_status),
        'posted_to_beds24_at': row.posted_to_beds24_at_text,
        'posted_by_user_id': row.posted_by_user_id,
        'posted_by_name': row.posted_by.full_name if row.posted_by and row.posted_by.full_name else (row.posted_by.username if row.posted_by else None),
        'created_by_user_id': row.created_by_user_id,
        'created_by_name': row.created_by.full_name if row.created_by and row.created_by.full_name else (row.created_by.username if row.created_by else None),
        'selected_by_user_id': row.selected_by_user_id,
        'selected_by_name': row.selected_by.full_name if row.selected_by and row.selected_by.full_name else (row.selected_by.username if row.selected_by else None),
        'later_payment_status': row.later_payment_status,
        'note': row.note,
        'dispute_note': row.dispute_note,
        'beds24_posting_reference': row.beds24_posting_reference,
        'settled_at_frontdesk_at': row.settled_at_frontdesk_at_text,
        'payment_date': row.payment_date,
        'bill_to': row.bill_to,
        'rejected_reason': row.rejected_reason,
        'synced_to_accounting': bool(row.synced_to_accounting),
        'last_sync_at': row.last_sync_at,
        'created_at': utc_iso(row.created_at),
        'updated_at': utc_iso(row.updated_at),
        'booking_snapshot': _serialize_in_house_booking_snapshot(row.booking_snapshot) if row.booking_snapshot else None,
    }


def _get_room_charge_postings_for_order(db: Session, order_id: int) -> list[RoomChargePosting]:
    return db.query(RoomChargePosting).options(
        selectinload(RoomChargePosting.order),
        selectinload(RoomChargePosting.booking_snapshot),
        selectinload(RoomChargePosting.posted_by),
        selectinload(RoomChargePosting.created_by),
        selectinload(RoomChargePosting.selected_by),
    ).filter(RoomChargePosting.order_id == int(order_id)).order_by(RoomChargePosting.id.asc()).all()


def _resolve_room_charge_snapshot(db: Session, payment) -> InHouseBookingSnapshot | None:
    snapshot_id = getattr(payment, 'room_charge_booking_snapshot_id', None)
    if not snapshot_id:
        return None
    row = db.get(InHouseBookingSnapshot, int(snapshot_id))
    if not row or not row.is_active:
        raise ValueError('Selected in-house booking snapshot is not available.')
    return row


def _derive_room_charge_order_source(row: PosOrder, payment) -> str:
    explicit = _clean_text(getattr(payment, 'room_charge_order_source', None))
    if explicit:
        norm = explicit.strip().lower().replace(' ', '_')
        if norm in ROOM_CHARGE_ORDER_SOURCES:
            return norm
    if str(row.order_type or '').strip().lower() == 'room_service':
        return 'room_service'
    return 'restaurant' if str(row.order_type or '').strip().lower() == 'dine_in' else 'cafe'


def _build_room_charge_posting(db: Session, row: PosOrder, payment_row: PosOrderPayment, payment, user_id: int | None = None) -> RoomChargePosting:
    snapshot = _resolve_room_charge_snapshot(db, payment)
    booking_date = _clean_text(getattr(payment, 'room_charge_booking_date', None)) or (snapshot.stay_date if snapshot else None) or row.business_date
    room_number = _clean_text(getattr(payment, 'room_charge_room_number', None)) or (snapshot.room_number if snapshot else None) or _infer_room_number(getattr(payment, 'reference_no', None), row.guest_name, row.table_label, getattr(payment, 'room_charge_guest_label', None))
    guest_label = _clean_text(getattr(payment, 'room_charge_guest_label', None)) or (snapshot.guest_label if snapshot else None) or (snapshot.guest_name if snapshot else None) or row.guest_name or room_number
    service_type = _clean_text(getattr(payment, 'room_charge_service_type', None)) or ('room_service' if str(row.order_type or '').strip().lower() == 'room_service' else 'signed_from_cafe')
    service_type = service_type.strip().lower().replace(' ', '_')
    if service_type not in ROOM_CHARGE_SERVICE_TYPES:
        raise ValueError('Room charge service type must be room_service or signed_from_cafe.')
    if not booking_date:
        raise ValueError('Room charge requires a booking date / stay date.')
    if not room_number:
        raise ValueError('Room charge requires a room number or selected in-house booking.')
    beds24_booking_id = booking_provider_identity.selected_booking_reference(
        snapshot, _clean_text(getattr(payment, 'room_charge_beds24_booking_id', None)),
    )
    posting = RoomChargePosting(
        posting_uuid=str(uuid.uuid4()),
        order_id=row.id,
        order_payment_id=payment_row.id,
        booking_snapshot_id=snapshot.id if snapshot else None,
        booking_date=booking_date,
        service_date=_clean_text(getattr(payment, 'room_charge_service_date', None)) or row.business_date,
        service_time=_clean_text(getattr(payment, 'room_charge_service_time', None)) or now_iso(),
        room_number=room_number,
        guest_label=guest_label,
        beds24_booking_id=beds24_booking_id,
        order_source=_derive_room_charge_order_source(row, payment),
        service_type=service_type,
        charge_amount=_money(payment_row.amount_applied),
        posting_status='pending_frontdesk_post',
        later_payment_status='pending',
        note=_clean_text(getattr(payment, 'room_charge_note', None)) or _clean_text(getattr(payment, 'note', None)),
        created_by_user_id=user_id,
        selected_by_user_id=user_id,
        bill_to=_clean_text(getattr(payment, 'room_charge_bill_to', None)),
    )
    db.add(posting)
    db.flush()
    _audit_event(db, action='room_charge.created', entity_type='room_charge_posting', entity_id=posting.id, user_id=user_id, details={'room_charge_posting_id': posting.id, 'order_id': row.id, 'room_number': posting.room_number, 'booking_date': posting.booking_date, 'charge_amount': posting.charge_amount}, commit=False)
    _audit_event(db, action='room_charge.booking_selected', entity_type='room_charge_posting', entity_id=posting.id, user_id=user_id, details={'room_charge_posting_id': posting.id, 'order_id': row.id, 'booking_snapshot_id': posting.booking_snapshot_id, 'room_number': posting.room_number, 'guest_label': posting.guest_label}, commit=False)
    return posting

def setting_json(db: Session, key: str, default: dict | list | None = None):
    row = db.query(SystemSetting).filter(SystemSetting.key == key).first()
    if not row:
        return default if default is not None else {}
    try:
        return json.loads(row.value_json or '{}')
    except Exception:
        return default if default is not None else {}


def save_setting_json(db: Session, key: str, value, username: str | None = None):
    row = db.query(SystemSetting).filter(SystemSetting.key == key).first()
    if not row:
        row = SystemSetting(key=key, value_json='{}', updated_by=username)
    row.value_json = json_dumps(value or {}, ensure_ascii=False)
    row.updated_by = username
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def repair_accounting_sync_api_base(db: Session) -> bool:
    row = db.query(SystemSetting).filter(SystemSetting.key == 'accounting_sync').first()
    if not row or LEGACY_ACCOUNTING_ROOT_API not in (row.value_json or ''):
        return False
    try:
        value = json.loads(row.value_json or '{}')
    except Exception:
        value = None
    if isinstance(value, dict):
        if value.get('api_base') != LEGACY_ACCOUNTING_ROOT_API:
            return False
        value['api_base'] = ACCOUNTING_SUBDOMAIN_API
        row.value_json = json_dumps(value, ensure_ascii=False)
    else:
        row.value_json = (row.value_json or '').replace(LEGACY_ACCOUNTING_ROOT_API, ACCOUNTING_SUBDOMAIN_API)
    row.updated_by = 'startup-repair'
    db.add(row)
    db.commit()
    return True


def ensure_default_outlet_registers(db: Session):
    if not db.query(Outlet).count():
        outlet = Outlet(code='RESTAURANT', name='Restaurant / Cafe', business_unit='F&B', is_active=True)
        db.add(outlet)
        db.commit()
        db.refresh(outlet)
        register = Register(
            outlet_id=outlet.id,
            code='MAINPOS',
            name='Main POS Drawer',
            register_type='cash_drawer',
            cash_tender_label='Cash',
            default_order_type='dine_in',
            is_active=True,
        )
        db.add(register)
        db.commit()
    default_sync = {
        'mode': 'current_erp',
        'api_base': settings.accounting_api_base,
        'api_token': '',
        'integration_secret': settings.accounting_integration_secret,
        'integration_token_path': settings.accounting_integration_token_path,
        'sync_orders': True,
        'sync_cash_movements': True,
        'sync_reconciliations': True,
        'catalog_items_path': '/menu/items',
        'catalog_skus_path': '/menu/skus',
        'current_erp_sales_path': '/menu/sales',
        'current_erp_cashflow_path': '/cashflow/transactions',
        'current_erp_reconciliation_path': '/reconciliations',
        'current_erp_transactions_lookup_path': '/cashflow/transactions',
        'current_erp_sales_lookup_path': '/menu/sales',
        'current_erp_reconciliations_lookup_path': '/reconciliations',
        'current_erp_financial_accounts_path': '/financial-accounts',
        'current_erp_transfers_path': '/transfers',
        'current_erp_receivables_path': '/receivables',
        'healthcheck_path': '/healthz',
    }
    if not db.query(SystemSetting).filter(SystemSetting.key == 'accounting_sync').first():
        save_setting_json(db, 'accounting_sync', default_sync, username='system')
    else:
        repair_accounting_sync_api_base(db)
    if not db.query(SystemSetting).filter(SystemSetting.key == 'ui_preferences').first():
        save_setting_json(db, 'ui_preferences', {'currency': 'PHP'}, username='system')



def _serialize_outlet(row: Outlet) -> dict:
    return {
        'id': row.id,
        'code': row.code,
        'name': row.name,
        'business_unit': row.business_unit,
        'is_active': bool(row.is_active),
        'notes': row.notes,
    }



def _serialize_register(row: Register) -> dict:
    return {
        'id': row.id,
        'outlet_id': row.outlet_id,
        'outlet_name': row.outlet.name if row.outlet else None,
        'code': row.code,
        'name': row.name,
        'register_type': row.register_type,
        'accounting_financial_account_id': row.accounting_financial_account_id,
        'accounting_financial_account_code': row.accounting_financial_account_code,
        'cash_tender_label': row.cash_tender_label,
        'default_order_type': row.default_order_type,
        'is_active': bool(row.is_active),
        'notes': row.notes,
    }



def _serialize_catalog_item(row: CatalogItem) -> dict:
    return {
        'id': row.id,
        'external_menu_item_id': row.external_menu_item_id,
        'external_sku_id': row.external_sku_id,
        'inventory_menu_item_id': row.inventory_menu_item_id,
        'inventory_variant_id': row.inventory_variant_id,
        'menu_item_name': row.menu_item_name,
        'sku_code': row.sku_code,
        'variant_name': row.variant_name,
        'display_name': row.display_name,
        'category_name': row.category_name,
        'module_slug': row.module_slug,
        'prep_station': normalize_kds_station(row.prep_station or row.module_slug),
        'price': row.price,
        'with_drink_price': row.with_drink_price,
        'pricing_role': row.pricing_role,
        'pricing_tags': json.loads(row.pricing_tags_json or '[]'),
        'conditional_prices': json.loads(row.conditional_prices_json or '[]'),
        'modifier_groups': json.loads(row.modifier_groups_json or '[]'),
        'tax_rate': row.tax_rate,
        'service_charge_rate': row.service_charge_rate,
        'is_active': bool(row.is_active),
        'is_available': bool(row.is_available),
        'availability_override': row.availability_override,
        'sort_order': row.sort_order,
        'accounting_hash': row.accounting_hash,
        'last_sync_at': row.last_sync_at,
        'notes': row.notes,
    }



def compute_session_expected_cash(db: Session, session_id: int, *, commit: bool = True) -> Decimal:
    session = db.get(RegisterSession, int(session_id))
    if not session:
        raise ValueError('Register session not found.')
    total_in = db.query(func.coalesce(func.sum(CashMovement.amount), 0)).filter(
        CashMovement.register_session_id == session.id,
        CashMovement.direction == 'in',
    ).scalar() or 0
    total_out = db.query(func.coalesce(func.sum(CashMovement.amount), 0)).filter(
        CashMovement.register_session_id == session.id,
        CashMovement.direction == 'out',
    ).scalar() or 0
    expected = _money(_money(total_in) - _money(total_out))
    session.closing_expected_cash = expected
    db.add(session)
    if commit:
        db.commit()
        db.refresh(session)
    else:
        db.flush()
    return expected



def _serialize_session(row: RegisterSession) -> dict:
    orders_count = len(row.orders or [])
    denomination_lines = []
    if row.denomination_json:
        try:
            denomination_lines = json.loads(row.denomination_json)
        except Exception:
            denomination_lines = []
    try:
        session_age_days = max((business_now().date() - datetime.fromisoformat(str(row.business_date)).date()).days, 0)
    except (TypeError, ValueError):
        session_age_days = None
    is_stale = bool(row.status == 'open' and row.business_date != today_iso())
    return {
        'id': row.id,
        'session_code': row.session_code,
        'register_id': row.register_id,
        'register_name': row.register.name if row.register else None,
        'register_accounting_financial_account_id': row.register.accounting_financial_account_id if row.register else None,
        'business_date': row.business_date,
        'shift_name': row.shift_name,
        'status': row.status,
        'opened_by_user_id': row.opened_by_user_id,
        'opened_by_name': row.opened_by.full_name if row.opened_by and row.opened_by.full_name else (row.opened_by.username if row.opened_by else None),
        'closed_by_user_id': row.closed_by_user_id,
        'closed_by_name': row.closed_by.full_name if row.closed_by and row.closed_by.full_name else (row.closed_by.username if row.closed_by else None),
        'opening_float': row.opening_float,
        'closing_actual_cash': row.closing_actual_cash,
        'closing_expected_cash': row.closing_expected_cash,
        'variance_amount': row.variance_amount,
        'opening_note': row.opening_note,
        'closing_note': row.closing_note,
        'close_mode': row.close_mode,
        'blind_close': bool(row.blind_close),
        'denomination_lines': denomination_lines,
        'variance_note': row.variance_note,
        'sign_off_name': row.close_sign_off_name,
        'sign_off_role': row.close_sign_off_role,
        'reopen_reason': row.reopen_reason,
        'reopen_note': row.reopen_note,
        'opened_at_text': row.opened_at_text,
        'closed_at_text': row.closed_at_text,
        'created_at': utc_iso(row.created_at),
        'updated_at': utc_iso(row.updated_at),
        'session_age_days': session_age_days,
        'is_stale': is_stale,
        'stale_reason': f'Business date is {row.business_date}; today is {today_iso()}.' if is_stale else None,
        'orders_count': orders_count,
    }



def _serialize_refund(row: Refund, include_details: bool = True) -> dict:
    data = {
        'id': row.id,
        'refund_uuid': row.refund_uuid,
        'refund_no': row.refund_no,
        'order_id': row.order_id,
        'order_no': row.order.order_no if row.order else None,
        'register_session_id': row.register_session_id,
        'register_id': row.register_id,
        'register_name': row.register.name if row.register else None,
        'cashier_user_id': row.cashier_user_id,
        'cashier_name': row.cashier.full_name if row.cashier and row.cashier.full_name else (row.cashier.username if row.cashier else None),
        'approved_by_user_id': row.approved_by_user_id,
        'approved_by_name': row.approved_by.full_name if row.approved_by and row.approved_by.full_name else (row.approved_by.username if row.approved_by else None),
        'refund_mode': row.refund_mode,
        'reason_code': row.reason_code,
        'reason_text': row.reason_text,
        'note': row.note,
        'subtotal_amount': row.subtotal_amount,
        'refunded_amount': row.refunded_amount,
        'synced_to_accounting': bool(row.synced_to_accounting),
        'last_sync_at': row.last_sync_at,
        'created_at': utc_iso(row.created_at),
        'updated_at': utc_iso(row.updated_at),
    }
    if include_details:
        data['lines'] = [
            {
                'id': line.id,
                'order_line_id': line.order_line_id,
                'item_name_snapshot': line.item_name_snapshot,
                'quantity': line.quantity,
                'unit_price': line.unit_price,
                'discount_amount': line.discount_amount,
                'refunded_line_total': line.refunded_line_total,
                'note': line.note,
            }
            for line in (row.lines or [])
        ]
        data['payments'] = [
            {
                'id': payment.id,
                'tender_type': payment.tender_type,
                'amount': payment.amount,
                'reference_no': payment.reference_no,
                'note': payment.note,
                'is_cash': bool(payment.is_cash),
                'accounting_financial_account_id': payment.accounting_financial_account_id,
            }
            for payment in (row.payments or [])
        ]
    return data


def _serialize_order(row: PosOrder, include_lines: bool = True, db: Session | None = None, *, room_charge_postings: list[RoomChargePosting] | None = None) -> dict:
    refunds = list(row.refunds or [])
    refunded_total = _money(sum((_money(refund.refunded_amount) for refund in refunds), Decimal('0')))
    refundable_balance = _money(max(_money(row.total_amount) - refunded_total, Decimal('0')))
    refund_status = 'none'
    if refunded_total >= MONEY_QUANTUM and refundable_balance < MONEY_QUANTUM:
        refund_status = 'fully_refunded'
    elif refunded_total >= MONEY_QUANTUM:
        refund_status = 'partially_refunded'
    settled_amount, folio_pending_amount = _order_settlement_totals(row)
    settlement_state = _order_settlement_state(row)
    if room_charge_postings is None:
        room_charge_postings = _get_room_charge_postings_for_order(db, row.id) if db else []
    room_charge_by_payment_id = {posting.order_payment_id: posting for posting in room_charge_postings if posting.order_payment_id}
    payment_breakdown = []
    for p in (row.payments or []):
        posting = room_charge_by_payment_id.get(p.id)
        payment_row = {
            'id': p.id,
            'tender_type': p.tender_type,
            'amount_applied': p.amount_applied,
            'amount_received': p.amount_received,
            'change_given': p.change_given,
            'reference_no': p.reference_no,
            'note': p.note,
            'is_cash': bool(p.is_cash),
            'accounting_financial_account_id': p.accounting_financial_account_id,
            **_payment_settlement_snapshot(p),
        }
        if posting:
            payment_row['room_charge_posting_status'] = posting.posting_status
            payment_row['room_charge_posting_status_label'] = _room_charge_status_label(posting.posting_status)
            payment_row['room_charge_posting'] = _serialize_room_charge_posting(posting)
        payment_breakdown.append(payment_row)
    data = {
        'id': row.id,
        'order_uuid': row.order_uuid,
        'order_no': row.order_no,
        'register_session_id': row.register_session_id,
        'register_id': row.register_id,
        'register_name': row.register.name if row.register else None,
        'register_accounting_financial_account_id': row.register.accounting_financial_account_id if row.register else None,
        'cashier_user_id': row.cashier_user_id,
        'cashier_name': row.cashier.full_name if row.cashier and row.cashier.full_name else (row.cashier.username if row.cashier else None),
        'business_date': row.business_date,
        'order_type': row.order_type,
        'source_channel': row.source_channel,
        'breakfast_reservation_id': row.breakfast_reservation_id,
        'breakfast_booking_key': row.breakfast_booking_key,
        'guest_name': row.guest_name,
        'service_area': row.service_area,
        'table_label': row.table_label,
        'seat_count': row.seat_count,
        'status': row.status,
        'kitchen_status': row.kitchen_status,
        'subtotal_amount': row.subtotal_amount,
        'discount_amount': row.discount_amount,
        'tax_amount': row.tax_amount,
        'service_charge_amount': row.service_charge_amount,
        'total_amount': row.total_amount,
        'paid_amount': row.paid_amount,
        'balance_due': row.balance_due,
        'settled_amount': settled_amount,
        'folio_pending_amount': folio_pending_amount,
        'settlement_state': settlement_state,
        'primary_tender': row.primary_tender,
        'note': row.note,
        'void_reason': row.void_reason,
        'synced_to_accounting': bool(row.synced_to_accounting),
        'last_sync_at': row.last_sync_at,
        'created_at': utc_iso(row.created_at),
        'updated_at': utc_iso(row.updated_at),
        'refunded_total': refunded_total,
        'refundable_balance': refundable_balance,
        'refund_status': refund_status,
        'payment_breakdown': payment_breakdown,
        'room_charge_postings': [_serialize_room_charge_posting(posting) for posting in room_charge_postings],
        'refunds': [_serialize_refund(refund, include_details=include_lines) for refund in refunds],
    }
    if include_lines:
        data['lines'] = [
            {
                'id': line.id,
                'catalog_item_id': line.catalog_item_id,
                'external_menu_item_id': line.external_menu_item_id,
                'external_sku_id': line.external_sku_id,
                'inventory_menu_item_id': line.catalog_item.inventory_menu_item_id if getattr(line, 'catalog_item', None) else None,
                **({'modifier_evidence': json.loads(line.modifier_evidence_json)}
                   if getattr(line, 'modifier_evidence_json', None) is not None else {}),
                'inventory_variant_id': line.catalog_item.inventory_variant_id if getattr(line, 'catalog_item', None) else None,
                'item_name_snapshot': line.item_name_snapshot,
                'prep_station': normalize_kds_station(line.prep_station),
                'quantity': line.quantity,
                'unit_price': line.unit_price,
                'discount_amount': line.discount_amount,
                'line_total': line.line_total,
                'kitchen_status': line.kitchen_status,
                'note': line.note,
                'sku_code': line.catalog_item.sku_code if getattr(line, 'catalog_item', None) else None,
            }
            for line in (row.lines or [])
        ]
    return data


def _serialize_cash_movement(row: CashMovement) -> dict:
    return {
        'id': row.id,
        'cash_event_uuid': row.cash_event_uuid,
        'register_session_id': row.register_session_id,
        'register_id': row.register_id,
        'register_name': row.register.name if row.register else None,
        'register_accounting_financial_account_id': row.register.accounting_financial_account_id if row.register else None,
        'source_order_id': row.source_order_id,
        'source_order_no': row.source_order.order_no if row.source_order else None,
        'event_date': row.event_date,
        'direction': row.direction,
        'movement_type': row.movement_type,
        'category': row.category,
        'amount': row.amount,
        'note': row.note,
        'reference_no': row.reference_no,
        'approved_by_user_id': row.approved_by_user_id,
        'approved_by_name': row.approved_by.full_name if row.approved_by and row.approved_by.full_name else (row.approved_by.username if row.approved_by else None),
        'accounting_financial_account_id': row.accounting_financial_account_id,
        'to_accounting_financial_account_id': row.to_accounting_financial_account_id,
        'destination_register_id': row.destination_register_id,
        'destination_register_name': row.destination_register.name if getattr(row, 'destination_register', None) else None,
        'transfer_group_uuid': row.transfer_group_uuid,
        'requires_approval': bool(row.requires_approval),
        'is_transfer': row.movement_type in {'safe_drop', 'bank_deposit', 'drawer_transfer'},
        'synced_to_accounting': bool(row.synced_to_accounting),
        'last_sync_at': row.last_sync_at,
    }



def outbox_suppression_reason(event_type: str | None, payload: dict | str | None) -> str | None:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload or '{}')
        except Exception:
            payload = {}
    payload = payload if isinstance(payload, dict) else {}
    if str(event_type or '') in {'order.finalized', 'order.voided'}:
        lines = payload.get('lines')
        # Malformed or non-dictionary line entries are not evidence of a
        # POS-local item. Keep those events visible for operator diagnosis.
        if isinstance(lines, list) and lines and all(isinstance(line, dict) for line in lines):
            if any(not line.get('external_menu_item_id') for line in lines):
                return 'Order contains a POS-local catalog line, so no Accounting sale delivery was attempted.'
    return None


def _serialize_outbox(row: SyncOutboxEvent) -> dict:
    local_only_reason = outbox_suppression_reason(row.event_type, row.payload_json)
    suppressible_statuses = {'pending', 'failed', 'error', 'blocked', 'inventory_pending', 'inventory_retry', 'suppressed'}
    inventory_reason = (
        not settings.inventory_integration_enabled
        and str(row.event_type or '').startswith('inventory.')
        and row.status in suppressible_statuses
    )
    is_suppressed = (bool(local_only_reason) and row.status in suppressible_statuses) or inventory_reason
    suppressed_reason = local_only_reason if local_only_reason else ('Inventory integration is not enabled.' if inventory_reason else None)
    return {
        'id': row.id,
        'event_uuid': row.event_uuid,
        'aggregate_type': row.aggregate_type,
        'aggregate_id': row.aggregate_id,
        'event_type': row.event_type,
        'idempotency_key': row.idempotency_key,
        'payload_json': ('{}' if row.event_type == register_close_evidence.STRICT_EVENT
                         else manual_room_posting_assertion.public_payload(row)),
        'status': 'suppressed' if is_suppressed else row.status,
        'stored_status': row.status,
        'suppressed_reason': suppressed_reason if is_suppressed else None,
        'retry_count': row.retry_count,
        'next_retry_at': row.next_retry_at,
        'last_attempt_at': row.last_attempt_at,
        'last_error': ('Manual posting assertion held; review its source.' if row.last_error else None)
        if row.event_type == manual_room_posting_assertion.EVENT else row.last_error,
        'synced_at': row.synced_at,
        'created_at': utc_iso(row.created_at),
    }



def list_outlets(db: Session):
    return [_serialize_outlet(row) for row in db.query(Outlet).order_by(Outlet.name.asc()).all()]


def create_outlet(db: Session, payload: OutletCreate):
    if db.query(Outlet).filter(Outlet.code == payload.code.strip()).first():
        raise ValueError('Outlet code already exists.')
    row = Outlet(**payload.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_outlet(row)


def update_outlet(db: Session, outlet_id: int, payload: OutletUpdate):
    row = db.get(Outlet, int(outlet_id))
    if not row:
        raise ValueError('Outlet not found.')
    data = payload.model_dump(exclude_unset=True)
    if 'code' in data and data['code']:
        dup = db.query(Outlet).filter(Outlet.code == data['code'], Outlet.id != row.id).first()
        if dup:
            raise ValueError('Outlet code already exists.')
    for key, value in data.items():
        setattr(row, key, value)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_outlet(row)


def list_registers(db: Session, only_active: bool = False):
    query = db.query(Register).options(selectinload(Register.outlet)).order_by(Register.name.asc())
    if only_active:
        query = query.filter(Register.is_active == True)
    return [_serialize_register(row) for row in query.all()]


def create_register(db: Session, payload: RegisterCreate):
    if not db.get(Outlet, int(payload.outlet_id)):
        raise ValueError('Outlet not found.')
    if db.query(Register).filter(Register.code == payload.code.strip()).first():
        raise ValueError('Register code already exists.')
    if payload.accounting_financial_account_id is not None and int(payload.accounting_financial_account_id) <= 0:
        raise ValueError('Accounting financial account ID must be a positive integer.')
    row = Register(**payload.model_dump())
    db.add(row)
    db.commit()
    row = db.query(Register).options(selectinload(Register.outlet)).filter(Register.id == row.id).first()
    return _serialize_register(row)


def update_register(db: Session, register_id: int, payload: RegisterUpdate):
    row = db.query(Register).options(selectinload(Register.outlet)).filter(Register.id == int(register_id)).first()
    if not row:
        raise ValueError('Register not found.')
    data = payload.model_dump(exclude_unset=True)
    if 'outlet_id' in data and data['outlet_id'] and not db.get(Outlet, int(data['outlet_id'])):
        raise ValueError('Outlet not found.')
    if 'code' in data and data['code']:
        dup = db.query(Register).filter(Register.code == data['code'], Register.id != row.id).first()
        if dup:
            raise ValueError('Register code already exists.')
    if 'accounting_financial_account_id' in data and data['accounting_financial_account_id'] is not None and int(data['accounting_financial_account_id']) <= 0:
        raise ValueError('Accounting financial account ID must be a positive integer.')
    for key, value in data.items():
        setattr(row, key, value)
    db.add(row)
    db.commit()
    row = db.query(Register).options(selectinload(Register.outlet)).filter(Register.id == row.id).first()
    return _serialize_register(row)


def list_catalog_items(db: Session, active_only: bool = False, available_only: bool = False, q: str | None = None):
    query = db.query(CatalogItem).order_by(CatalogItem.sort_order.asc(), CatalogItem.display_name.asc())
    if active_only:
        query = query.filter(CatalogItem.is_active == True)
    if available_only:
        query = query.filter(CatalogItem.is_available == True)
    if q:
        like = f'%{q.strip()}%'
        query = query.filter(
            CatalogItem.display_name.ilike(like)
            | CatalogItem.menu_item_name.ilike(like)
            | CatalogItem.category_name.ilike(like)
        )
    return [_serialize_catalog_item(row) for row in query.all()]


def create_catalog_item(db: Session, payload: CatalogItemCreate):
    if payload.external_sku_id and db.query(CatalogItem).filter(CatalogItem.external_sku_id == payload.external_sku_id).first():
        raise ValueError('Catalog item external_sku_id already exists.')
    row = CatalogItem(**payload.model_dump())
    _validated_catalog_financials(row)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_catalog_item(row)


def update_catalog_item(db: Session, item_id: int, payload: CatalogItemUpdate):
    row = db.get(CatalogItem, int(item_id))
    if not row:
        raise ValueError('Catalog item not found.')
    data = payload.model_dump(exclude_unset=True)
    is_synced = bool(row.inventory_menu_item_id or row.inventory_variant_id or row.external_menu_item_id or row.external_sku_id)
    if is_synced:
        forbidden = set(data) - {'is_available'}
        if forbidden:
            raise ValueError('Inventory owns synced catalog details. POS can only set a local sold-out override.')
        if 'is_available' in data:
            requested = bool(data['is_available'])
            row.availability_override = False if not requested else None
            row.is_available = requested
        db.add(row)
        db.commit()
        db.refresh(row)
        return _serialize_catalog_item(row)
    for key, value in data.items():
        setattr(row, key, value)
    _validated_catalog_financials(row)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_catalog_item(row)


def delete_catalog_item(db: Session, item_id: int):
    row = db.get(CatalogItem, int(item_id))
    if not row:
        raise ValueError('Catalog item not found.')
    if row.inventory_menu_item_id or row.inventory_variant_id or row.external_menu_item_id or row.external_sku_id:
        raise ValueError('Inventory-owned catalog items cannot be deleted from POS.')
    db.delete(row)
    db.commit()
    return {'ok': True}


def _order_no_from_id(order_id: int, business_date: str):
    ymd = (business_date or today_iso()).replace('-', '')
    return f'POS-{ymd}-{int(order_id):06d}'


def _next_session_code(db: Session, register: Register, business_date: str):
    ymd = (business_date or today_iso()).replace('-', '')
    count = db.query(RegisterSession).filter(RegisterSession.register_id == register.id, RegisterSession.business_date == business_date).count() + 1
    return f'SES-{register.code}-{ymd}-{count:02d}'


def create_outbox_event(db: Session, *, aggregate_type: str, aggregate_id: int, event_type: str, payload: dict, idempotency_key: str | None = None):
    key = idempotency_key or f'{event_type}:{aggregate_id}'
    suppression_reason = outbox_suppression_reason(event_type, payload)
    existing = db.query(SyncOutboxEvent).filter(SyncOutboxEvent.idempotency_key == key).first()
    if existing:
        if existing.event_type in register_close_evidence.CLOSE_EVENTS or event_type in register_close_evidence.CLOSE_EVENTS:
            # A reopened session reuses its Accounting identity. Preserve the first
            # submission even when its acknowledgement was lost during transport.
            if (existing.event_type not in register_close_evidence.CLOSE_EVENTS or event_type != 'session.closed'
                    or existing.aggregate_type != aggregate_type
                    or existing.aggregate_id != int(aggregate_id)):
                raise ValueError('Register close identity conflicts with another event.')
            original = json.loads(existing.payload_json)
            if existing.event_type == register_close_evidence.STRICT_EVENT and 'close_identity' not in payload:
                original.pop('close_identity', None)
            if original != json.loads(json_dumps(payload)):
                existing.status = 'blocked'
                existing.last_error = 'Reclosed shift differs from the original count. Review both records with Accounting.'
                db.flush()
            return existing
        if manual_room_posting_assertion.EVENT in (existing.event_type, event_type):
            if (existing.event_type != event_type or existing.aggregate_type != aggregate_type
                    or existing.aggregate_id != int(aggregate_id)
                    or json.loads(existing.payload_json) != json.loads(json_dumps(payload))):
                raise ValueError('Manual posting assertion evidence changed. Review the original event.')
            return existing
        if 'order.finalized' in (existing.event_type, event_type):
            if (existing.event_type != event_type or existing.aggregate_type != aggregate_type
                    or existing.aggregate_id != int(aggregate_id)
                    or json.loads(existing.payload_json) != json.loads(json_dumps(payload))):
                raise ValueError('Finalized sale evidence changed. Review the original order.')
            return existing
        if 'room_charge.request_created' in (existing.event_type, event_type):
            # The first POS charge request owns the evidence. Never retrofit
            # a legacy request with newly observed booking identity on retry.
            if (existing.event_type != event_type or existing.aggregate_type != aggregate_type
                    or existing.aggregate_id != int(aggregate_id)
                    or json.loads(existing.payload_json) != json.loads(json_dumps(payload))):
                raise ValueError('Room charge request evidence changed. Review the original event.')
            return existing
        if 'payment.collected' in (existing.event_type, event_type):
            # The first persisted payment evidence owns this identity, including
            # older payloads without an explicit order_id. A retry cannot revise
            # an Accounting receipt after its original delivery.
            if (existing.event_type != event_type or existing.aggregate_type != aggregate_type
                    or existing.aggregate_id != int(aggregate_id)
                    or json.loads(existing.payload_json) != json.loads(json_dumps(payload))):
                raise ValueError('Collected payment evidence changed. Review the original order.')
            return existing
        if str(event_type).startswith('inventory.'):
            # The Inventory receiver may already have applied this event even
            # when its acknowledgement was lost. Rewriting an outbox payload
            # under the same idempotency key can apply a different SKU/quantity
            # on retry or make a later void reverse the wrong stock movement.
            # Treat the first persisted Inventory event as immutable.
            if (
                existing.event_type != event_type
                or existing.aggregate_type != aggregate_type
                or existing.aggregate_id != int(aggregate_id)
            ):
                raise ValueError('Inventory outbox idempotency key conflicts with a different source event.')
            return existing
        existing.payload_json = json_dumps(payload, ensure_ascii=False)
        if suppression_reason:
            existing.status = 'suppressed'
            existing.last_error = suppression_reason
        elif existing.status in {'failed', 'blocked', 'suppressed'}:
            existing.status = 'pending'
            existing.last_error = None
        db.add(existing)
        db.flush()
        return existing
    event_uuid = str(uuid.uuid4())
    if event_type == 'session.closed' and register_close_evidence.enabled():
        # Keep the same uniqueness key across versions. Older workers must hold
        # this event instead of dropping the extension on the legacy route.
        event_type = register_close_evidence.STRICT_EVENT
        payload = dict(payload, close_identity=register_close_evidence.capture(
            db, payload.get('closed_by_user_id'), event_uuid))
    event = SyncOutboxEvent(
        event_uuid=event_uuid,
        aggregate_type=aggregate_type,
        aggregate_id=int(aggregate_id),
        event_type=event_type,
        idempotency_key=key,
        payload_json=json_dumps(payload, ensure_ascii=False),
        status='suppressed' if suppression_reason else 'pending',
        last_error=suppression_reason,
    )
    db.add(event)
    db.flush()
    return event


def open_register_session(db: Session, payload: RegisterSessionOpen, user_id: int | None = None):
    register = db.query(Register).options(selectinload(Register.outlet)).filter(Register.id == int(payload.register_id)).with_for_update().first()
    if not register:
        raise ValueError('Register not found.')
    if not register.accounting_financial_account_id:
        raise ValueError('This register is missing its Accounting drawer mapping. Ask a manager to map the register before opening a shift.')
    existing = db.query(RegisterSession).filter(RegisterSession.register_id == register.id, RegisterSession.status == 'open').first()
    if existing:
        raise ValueError('This register already has an open session.')
    row = RegisterSession(
        session_code=_next_session_code(db, register, payload.business_date),
        register_id=register.id,
        business_date=payload.business_date,
        shift_name=payload.shift_name,
        status='open',
        opened_by_user_id=user_id,
        opening_float=_validated_money(payload.opening_float, 'Opening float'),
        opening_note=payload.opening_note,
        opened_at_text=now_iso(),
        closing_expected_cash=_validated_money(payload.opening_float, 'Opening float'),
    )
    db.add(row)
    db.flush()
    _audit_event(db, action='session.opened', entity_type='register_session', entity_id=row.id, user_id=user_id, details={'session_id': row.id, 'session_code': row.session_code, 'register_id': row.register_id, 'opening_float': row.opening_float}, commit=False)
    if row.opening_float > 0:
        create_cash_movement(
            db,
            CashMovementCreate(
                register_session_id=row.id,
                direction='in',
                movement_type='opening_float',
                category='Opening Float',
                amount=row.opening_float,
                note=payload.opening_note,
                accounting_financial_account_id=register.accounting_financial_account_id,
            ),
            approved_by_user_id=user_id,
            source_order_id=None,
            create_outbox=True,
            commit=False,
        )
    # Do not leave an open session without its opening float, audit or outbox.
    db.commit()
    row = db.query(RegisterSession).options(selectinload(RegisterSession.register), selectinload(RegisterSession.opened_by), selectinload(RegisterSession.orders)).filter(RegisterSession.id == row.id).first()
    return _serialize_session(row)


def list_register_sessions(db: Session, status: str | None = None, register_id: int | None = None, limit: int = 200):
    query = db.query(RegisterSession).options(
        selectinload(RegisterSession.register),
        selectinload(RegisterSession.opened_by),
        selectinload(RegisterSession.closed_by),
        selectinload(RegisterSession.orders),
    ).order_by(RegisterSession.id.desc())
    if status:
        query = query.filter(RegisterSession.status == status)
    if register_id:
        query = query.filter(RegisterSession.register_id == int(register_id))
    return [_serialize_session(row) for row in query.limit(limit).all()]


def get_register_session(db: Session, session_id: int):
    row = db.query(RegisterSession).options(
        selectinload(RegisterSession.register),
        selectinload(RegisterSession.opened_by),
        selectinload(RegisterSession.closed_by),
        selectinload(RegisterSession.orders).selectinload(PosOrder.lines),
    ).filter(RegisterSession.id == int(session_id)).first()
    if not row:
        raise ValueError('Register session not found.')
    data = _serialize_session(row)
    data['orders'] = [_serialize_order(order, include_lines=True, db=db) for order in (row.orders or [])]
    return data


def close_register_session(db: Session, session_id: int, payload: RegisterSessionClose, user_id: int | None = None, *, commit: bool = True):
    row = db.query(RegisterSession).options(selectinload(RegisterSession.register)).filter(RegisterSession.id == int(session_id)).with_for_update().first()
    if not row:
        raise ValueError('Register session not found.')
    if row.status != 'open':
        raise ValueError('Only open sessions can be closed.')
    if not row.register or not row.register.accounting_financial_account_id:
        raise ValueError('This register is missing its Accounting drawer mapping. Ask a manager to map the register before closing the shift.')
    expected = compute_session_expected_cash(db, row.id, commit=False)
    close_mode = (payload.close_mode or ('blind' if payload.blind_close else 'verified')).strip().lower()
    row.closing_actual_cash = _validated_money(payload.closing_actual_cash, 'Closing actual cash')
    row.variance_amount = _money(row.closing_actual_cash - expected)
    row.close_mode = close_mode
    row.blind_close = bool(payload.blind_close or close_mode == 'blind')
    row.denomination_json = json_dumps([line.model_dump() for line in (payload.denomination_lines or [])]) if payload.denomination_lines else '[]'
    row.variance_note = (payload.variance_note or '').strip() or None
    row.close_sign_off_name = (payload.sign_off_name or '').strip() or None
    row.close_sign_off_role = (payload.sign_off_role or '').strip() or None
    note_parts = [payload.closing_note or '']
    if close_mode == 'blind':
        note_parts.append('Blind close submitted.')
    if abs(row.variance_amount) >= MONEY_QUANTUM:
        note_parts.append(f'Variance investigation required: {row.variance_amount:.2f}')
    if row.variance_note:
        note_parts.append(f'Variance note: {row.variance_note}')
    if row.close_sign_off_name:
        note_parts.append(f'Signed off by: {row.close_sign_off_name}{f" ({row.close_sign_off_role})" if row.close_sign_off_role else ""}')
    row.closing_note = ' '.join([p for p in note_parts if p]).strip() or None
    row.closed_by_user_id = user_id
    row.closed_at_text = now_iso()
    row.status = 'closed'
    db.add(row)
    db.flush()
    create_outbox_event(
        db,
        aggregate_type='register_session',
        aggregate_id=row.id,
        event_type='session.closed',
        payload={
            'session_id': row.id,
            'session_code': row.session_code,
            'register_id': row.register_id,
            'business_date': row.business_date,
            'closed_by_user_id': row.closed_by_user_id,
            'closed_at': row.closed_at_text,
            'closing_actual_cash': row.closing_actual_cash,
            'closing_expected_cash': row.closing_expected_cash,
            'variance_amount': row.variance_amount,
            'close_mode': close_mode,
            'blind_close': bool(payload.blind_close or close_mode == 'blind'),
            'denomination_lines': [line.model_dump() for line in (payload.denomination_lines or [])],
            'variance_note': row.variance_note,
            'sign_off_name': row.close_sign_off_name,
            'sign_off_role': row.close_sign_off_role,
            'register_accounting_financial_account_id': row.register.accounting_financial_account_id,
        },
    )
    _audit_event(db, action='session.closed', entity_type='register_session', entity_id=row.id, user_id=user_id, details={'session_id': row.id, 'session_code': row.session_code, 'variance_amount': row.variance_amount, 'close_mode': close_mode, 'variance_note': row.variance_note, 'sign_off_name': row.close_sign_off_name}, commit=False)
    if commit:
        db.commit()
    else:
        db.flush()
    row = db.query(RegisterSession).options(selectinload(RegisterSession.register), selectinload(RegisterSession.opened_by), selectinload(RegisterSession.closed_by), selectinload(RegisterSession.orders)).filter(RegisterSession.id == row.id).first()
    return _serialize_session(row)


def reopen_register_session(db: Session, session_id: int, payload: RegisterSessionReopen, user_id: int | None = None, approved_by_user_id: int | None = None):
    # Opening a new session already locks the parent Register. A reopen must
    # acquire that same lock *before* inspecting open sessions; otherwise two
    # different closed sessions can both pass the check concurrently.
    # Read only the foreign key first to preserve a consistent lock order.
    target = db.query(RegisterSession.register_id).filter(RegisterSession.id == int(session_id)).first()
    if not target:
        raise ValueError('Register session not found.')
    register = db.query(Register).filter(Register.id == target.register_id).with_for_update().first()
    if not register:
        raise ValueError('Register not found.')
    row = db.query(RegisterSession).options(selectinload(RegisterSession.register)).filter(
        RegisterSession.id == int(session_id),
    ).with_for_update().populate_existing().first()
    if not row:
        raise ValueError('Register session not found.')
    if row.status != 'closed':
        raise ValueError('Only closed sessions can be reopened.')
    existing_open = db.query(RegisterSession).filter(RegisterSession.register_id == row.register_id, RegisterSession.status == 'open', RegisterSession.id != row.id).first()
    if existing_open:
        raise ValueError('Another session is already open for this register.')
    approval = _record_approval(db, approval_type='reopen_session', entity_type='register_session', entity_id=row.id, requested_by_user_id=user_id, approved_by_user_id=approved_by_user_id, requested_reason=payload.reason, decision_note=payload.note, request_details={'session_id': row.id, 'session_code': row.session_code, 'reason': payload.reason}, required=True, commit=False)
    row.status = 'open'
    reopen_note = f"Reopened at {now_iso()}"
    if payload.reason:
        reopen_note += f". Reason: {payload.reason}"
    row.closing_note = ' '.join([p for p in [row.closing_note, reopen_note] if p]).strip()
    row.reopen_reason = payload.reason
    row.reopen_note = payload.note
    row.closed_by_user_id = user_id
    row.closed_at_text = None
    row.closing_actual_cash = None
    row.variance_amount = 0
    db.add(row)
    _audit_event(db, action='session.reopened', entity_type='register_session', entity_id=row.id, user_id=user_id, details={'session_id': row.id, 'session_code': row.session_code, 'reason': payload.reason, 'approval_id': approval.get('id') if approval else None}, commit=False)
    db.commit()
    row = db.query(RegisterSession).options(selectinload(RegisterSession.register), selectinload(RegisterSession.opened_by), selectinload(RegisterSession.closed_by), selectinload(RegisterSession.orders)).filter(RegisterSession.id == row.id).first()
    return _serialize_session(row)


class OrderCreateReplayConflict(ValueError):
    pass


def _creation_identity(payload):
    if payload.client_request_id is None:
        return None, None
    try:
        key = uuid.UUID(payload.client_request_id)
    except (ValueError, AttributeError):
        raise ValueError('Invalid order creation request ID.')
    if key.version != 4 or str(key) != payload.client_request_id.lower():
        raise ValueError('Invalid order creation request ID.')
    data = payload.model_dump(exclude={'client_request_id','approved_by_user_id','approval_grant_uuid'})
    def canonical(value):
        if isinstance(value, Decimal):
            return format(value.normalize(), 'f') if value else '0'
        if isinstance(value, Enum):
            return canonical(value.value)
        if isinstance(value, (datetime, date, time)):
            return value.isoformat()
        if isinstance(value, uuid.UUID):
            return str(value)
        if isinstance(value, dict):
            return {k:canonical(v) for k,v in value.items()}
        if isinstance(value, (list, tuple)):
            return [canonical(v) for v in value]
        return value
    digest = hashlib.sha256(json.dumps(canonical(data),sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'hidden-oasis-pos/order-create/{key}')), digest


def find_order_creation_replay(db, payload, user_id):
    order_uuid, digest = _creation_identity(payload)
    if order_uuid is None:
        return None
    row = db.query(PosOrder).filter(PosOrder.order_uuid == order_uuid).populate_existing().first()
    if row is None:
        return None
    if (row.creation_payload_digest != digest or row.cashier_user_id != user_id
            or (row.creation_modifier_presence is not None
                and row.creation_modifier_presence != modifier_evidence.creation_presence(payload.lines))):
        raise OrderCreateReplayConflict('This creation request was already used. Check Orders before submitting a new ticket.')
    result = get_order(db,row.id)
    result['creation_replayed'] = True
    return result


def lock_order_creation_session(db,payload):
    # Serialize same-session creates before approval consumption.
    return db.query(RegisterSession).options(selectinload(RegisterSession.register)).filter(RegisterSession.id == int(payload.register_session_id)).with_for_update().populate_existing().first()


def create_order(db: Session, payload: OrderCreate, user_id: int | None = None, *, breakfast_authorization=None):
    if (payload.source_channel == "canonical_breakfast") != bool(breakfast_authorization):
        raise ValueError("Breakfast pricing requires an Accounting-authorized reservation.")
    replay = find_order_creation_replay(db,payload,user_id)
    if replay is not None:
        return replay
    session = lock_order_creation_session(db,payload)
    replay = find_order_creation_replay(db,payload,user_id)
    if replay is not None:
        return replay
    request_uuid, digest = _creation_identity(payload)
    if not session:
        raise ValueError('Register session not found.')
    if session.status != 'open':
        raise ValueError('Order can only be created on an open session.')
    if settings.is_strict_environment and session.business_date != today_iso():
        raise ValueError(
            f'This register session is stale ({session.business_date}). Close or roll forward the session before creating an order for {today_iso()}.'
        )
    if not payload.lines:
        raise ValueError('Order must contain at least one line.')
    row = PosOrder(
        order_uuid=request_uuid or str(uuid.uuid4()),
        creation_payload_digest=digest,
        creation_modifier_presence=modifier_evidence.creation_presence(payload.lines),
        breakfast_reservation_id=breakfast_authorization.get("reservation_id") if breakfast_authorization else None,
        breakfast_booking_key=breakfast_authorization.get("booking_key") if breakfast_authorization else None,
        order_no=f'PENDING-{uuid.uuid4()}',
        register_session_id=session.id,
        register_id=session.register_id,
        cashier_user_id=user_id,
        business_date=session.business_date,
        order_type=payload.order_type or session.register.default_order_type,
        source_channel=payload.source_channel,
        guest_name=payload.guest_name,
        service_area=_clean_text(payload.service_area),
        table_label=payload.table_label,
        seat_count=payload.seat_count,
        status='draft',
        kitchen_status='queued',
        note=payload.note,
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        replay = find_order_creation_replay(db,payload,user_id)
        if replay is not None:
            return replay
        raise
    row.order_no = _order_no_from_id(row.id, session.business_date)
    _rebuild_order_lines(db, row, payload.lines, breakfast_authorization=breakfast_authorization)
    db.add(row)
    if breakfast_authorization:
        from app.services.breakfast_orders import enqueue_link
        from app.services.breakfast_preparation import queue
        queue(db,row,breakfast_authorization,user_id)
        enqueue_link(db,row)
        if _money(row.total_amount)==0:
            # Included-only meals need no fake tender or accounting cash movement.
            row.status='paid'
            row.primary_tender='included_breakfast'
            row.paid_amount=Decimal('0')
            row.balance_due=Decimal('0')
            db.flush()
            snapshot=_serialize_order(row,include_lines=True,db=db)
            create_outbox_event(db,aggregate_type='order',aggregate_id=row.id,event_type='order.finalized',payload=snapshot)
            from app.services.inventory_integration import enqueue_inventory_event
            enqueue_inventory_event(db,snapshot,'sale_completed',commit=False)
    if float(row.discount_amount or 0) > 0:
        _record_approval(db, approval_type='discount', entity_type='order', entity_id=row.id, requested_by_user_id=user_id, approved_by_user_id=getattr(payload, 'approved_by_user_id', None), requested_reason='Order discount applied', request_details={'order_id': row.id, 'order_no': row.order_no, 'discount_amount': row.discount_amount}, required=True, commit=False)
    _audit_event(db, action='order.created', entity_type='order', entity_id=row.id, user_id=user_id, details={'order_id': row.id, 'order_no': row.order_no, 'status': row.status, 'total_amount': row.total_amount, 'discount_amount': row.discount_amount}, commit=False)
    db.commit()
    row = db.query(PosOrder).options(selectinload(PosOrder.lines), selectinload(PosOrder.payments), selectinload(PosOrder.register), selectinload(PosOrder.cashier)).filter(PosOrder.id == row.id).first()
    _publish_kds_refresh(_order_stations(row), reason='ticket_created', payload={'order_id': row.id, 'order_no': row.order_no})
    return _serialize_order(row, include_lines=True, db=db)


def _rebuild_order_lines(db: Session, row: PosOrder, line_payloads, *, breakfast_authorization=None):
    """Validate catalog availability under row locks before replacing order lines.

    An item already accepted on this order can be retained or reduced after it
    sells out, but cannot be added or increased while unavailable. New orders
    have no accepted quantities, so every unavailable item is rejected.
    """
    requested_lines = list(line_payloads or [])
    accepted_quantities = {}
    for line in row.lines:
        item_id = int(line.catalog_item_id)
        accepted_quantities[item_id] = accepted_quantities.get(item_id, Decimal('0')) + _quantity(line.quantity)

    requested_quantities = {}
    for item in requested_lines:
        item_id = getattr(item, 'catalog_item_id', None)
        if item_id is None and isinstance(item, dict):
            item_id = item.get('catalog_item_id')
        item_id = int(item_id or 0)
        qty_value = getattr(item, 'quantity', None)
        if qty_value is None and isinstance(item, dict):
            qty_value = item.get('quantity')
        qty = _validated_quantity(qty_value)
        requested_quantities[item_id] = requested_quantities.get(item_id, Decimal('0')) + qty

    # Lock in a deterministic order. PostgreSQL catalog updates wait for the
    # checkout transaction so the stock status cannot change between this
    # check and the order commit; refresh any catalog data cached in the session.
    catalogs = db.query(CatalogItem).filter(
        CatalogItem.id.in_(requested_quantities)
    ).order_by(CatalogItem.id).with_for_update().populate_existing().all()
    catalog_by_id = {catalog.id: catalog for catalog in catalogs}
    for item_id, requested_qty in requested_quantities.items():
        catalog = catalog_by_id.get(item_id)
        if not catalog:
            raise ValueError(f'Catalog item {item_id} not found.')
        if requested_qty > accepted_quantities.get(item_id, Decimal('0')):
            label = catalog.display_name or catalog.menu_item_name
            if not catalog.is_active:
                raise ValueError(f'{label} is inactive. Refresh the catalog and remove this item.')
            if not catalog.is_available or catalog.availability_override is False:
                raise ValueError(f'{label} is sold out. Refresh the catalog and remove this item.')

    # Compute and validate the complete replacement before mutating the order.
    planned_lines = []
    subtotal = Decimal('0')
    discount = Decimal('0')
    tax_amount = Decimal('0')
    service_charge = Decimal('0')
    stations = []
    payload_catalog = [
        catalog for catalog in catalogs
        if catalog.is_active and catalog.is_available and catalog.availability_override is not False
    ]
    from app.services.selling_rules import conditional_prices, pricing_tags, resolve_unit_price

    # One consistent Inventory pricing-rule snapshot for this complete checkout.
    # Avoid one SystemSetting query per conditional-priced order line.
    pricing_rules = None
    has_qualifying_drink = any(c.pricing_role == 'drink' for c in payload_catalog)
    for item_index, item in enumerate(requested_lines):
        catalog_item_id = getattr(item, 'catalog_item_id', None)
        if catalog_item_id is None and isinstance(item, dict):
            catalog_item_id = item.get('catalog_item_id')
        catalog = catalog_by_id[int(catalog_item_id or 0)]
        qty_value = getattr(item, 'quantity', None)
        if qty_value is None and isinstance(item, dict):
            qty_value = item.get('quantity')
        qty = _quantity(qty_value)
        unit_price_value = getattr(item, 'unit_price', None)
        if unit_price_value is None and isinstance(item, dict):
            unit_price_value = item.get('unit_price')
        catalog_price, tax_rate, service_rate = _validated_catalog_financials(catalog)
        if conditional_prices(catalog) and pricing_tags(catalog):
            if pricing_rules is None:
                meta = setting_json(db, 'catalog_sync', default={})
                pricing_rules = meta.get('pricing_rules') if isinstance(meta, dict) else []
                if not isinstance(pricing_rules, list):
                    pricing_rules = []
            qualified_pastry_price = _money(resolve_unit_price(
                db, catalog, payload_catalog, rules=pricing_rules,
            ))
        else:
            qualified_pastry_price = _money(catalog.with_drink_price) if has_qualifying_drink and catalog.pricing_role == 'pastry' and catalog.with_drink_price is not None else catalog_price
        requested_modifiers = getattr(item, 'modifiers', None)
        if requested_modifiers is None and isinstance(item, dict): requested_modifiers = item.get('modifiers')
        modifier_total = validated_modifier_total(
            catalog.display_name or catalog.menu_item_name or 'Catalog item',
            catalog.modifier_groups_json,
            requested_modifiers,
        )
        if breakfast_authorization and item_index < len(breakfast_authorization['choices']):
            choice=breakfast_authorization['choices'][item_index]
            base_price=Decimal(str(choice['base_price']))
            snapshot=Decimal(str(breakfast_authorization['additional_price_snapshot']))
            expected_base=Decimal('0') if choice['charge_kind']=='included' else snapshot
            if (choice['catalog_item_id']!=catalog.id or qty!=1 or choice['charge_kind'] not in {'included','additional'}
                or not base_price.is_finite() or not snapshot.is_finite() or base_price!=expected_base or not 0<=snapshot<=Decimal('1000000')
                or snapshot!=snapshot.quantize(Decimal('0.01')) or modifier_total<0 or tax_rate or service_rate):
                raise ValueError('Breakfast meal pricing or catalog setup changed. Reconcile the original reservation.')
            if not is_breakfast_catalog_item(catalog):
                raise ValueError('Breakfast reservation requires an eligible Breakfast menu item.')
            qualified_pastry_price=base_price
        expected_unit_price = _validated_money(
            qualified_pastry_price + modifier_total,
            f'{catalog.display_name} unit price',
        )
        unit_price = _validated_money(
            unit_price_value if unit_price_value is not None else expected_unit_price,
            f'{catalog.display_name} unit price',
        )
        if unit_price != expected_unit_price:
            raise ValueError(
                f'{catalog.display_name or catalog.menu_item_name} price does not match the current catalog price. '
                'Refresh the catalog and use the discount workflow for an authorized reduction.'
            )
        discount_value = getattr(item, 'discount_amount', None)
        if discount_value is None and isinstance(item, dict):
            discount_value = item.get('discount_amount')
        line_discount = _validated_money(discount_value, f'{catalog.display_name} discount')
        gross = _validated_money(qty * unit_price, f'{catalog.display_name} line gross')
        if line_discount > gross:
            raise ValueError(f'{catalog.display_name} discount cannot exceed the line gross amount.')
        line_total = _validated_money(gross - line_discount, f'{catalog.display_name} line total')
        tax_amount += line_total * tax_rate
        service_charge += line_total * service_rate
        subtotal += gross
        discount += line_discount
        prep_station = normalize_kds_station(catalog.prep_station or catalog.module_slug)
        stations.append(prep_station)
        requested_status = getattr(item, 'kitchen_status', None)
        if requested_status is None and isinstance(item, dict):
            requested_status = item.get('kitchen_status')
        requested_status = str(requested_status or 'queued').strip().lower()
        if requested_status not in {'held', 'queued'}:
            requested_status = 'queued'
        planned_lines.append(PosOrderLine(
            modifier_evidence_json=modifier_evidence.capture(
                item, catalog.modifier_groups_json, requested_modifiers),
            catalog_item_id=catalog.id,
            external_menu_item_id=catalog.external_menu_item_id,
            external_sku_id=catalog.external_sku_id,
            item_name_snapshot=catalog.display_name,
            prep_station=prep_station,
            quantity=qty,
            unit_price=unit_price,
            discount_amount=line_discount,
            line_total=line_total,
            kitchen_status=requested_status,
            acknowledgement_state='unacknowledged',
            item_readiness='not_ready',
            ready_quantity=0,
            note=(item.get('note') if isinstance(item, dict) else getattr(item, 'note', None)),
        ))
    # Match unchanged lines against their exact accepted food and financial
    # details. Reopening a saved order to collect payment must not silently
    # create a fresh kitchen ticket or discard its prep/ready/served history.
    # Do not infer a changed food line from its name or catalog ID alone.
    def ticket_signature(line):
        return (
            line.catalog_item_id, line.external_menu_item_id, line.external_sku_id,
            line.item_name_snapshot, line.prep_station, _quantity(line.quantity),
            _money(line.unit_price), _money(line.discount_amount), _money(line.line_total),
            (line.note or ''), line.modifier_evidence_json,
        )

    def same_ticket(saved, planned):
        saved_signature = ticket_signature(saved)
        planned_signature = ticket_signature(planned)
        if saved_signature == planned_signature:
            return True
        # A pre-evidence ticket may be reopened by an older client that sends
        # an empty default. Retain the original unknown instead of asserting
        # that a historical selection was explicitly empty.
        return (saved.modifier_evidence_json is None
                and planned.modifier_evidence_json == '[]'
                and saved_signature[:-1] == planned_signature[:-1])

    unmatched = list(row.lines)
    additions = []
    for planned in planned_lines:
        candidate = next((line for line in unmatched if same_ticket(line, planned)), None)
        if candidate is None:
            additions.append(planned)
        else:
            unmatched.remove(candidate)

    # Orders already acted upon need an explicit correction/void workflow,
    # not deletion and recreation of accepted kitchen lines. A user can
    # append new lines while preserving existing tickets.
    progressed = {'acknowledged', 'in_progress', 'ready', 'served'}
    if any(line.kitchen_status in progressed
           or line.acknowledgement_state == 'acknowledged'
           or line.prep_started_at_text or line.ready_at_text or line.served_at_text
           or _quantity(line.ready_quantity)
           for line in unmatched):
        raise ValueError('Kitchen has already acted on an edited or removed ticket. Leave that item unchanged and ask a supervisor to review the correction.')

    # Only changed, unstarted lines may reach the delete-orphan flush. Keep
    # all matched rows attached to preserve primary keys and history.
    for line in unmatched:
        row.lines.remove(line)
    if unmatched:
        db.flush()
    row.lines.extend(additions)
    row.subtotal_amount = _money(subtotal)
    row.discount_amount = _money(discount)
    row.tax_amount = _money(tax_amount)
    row.service_charge_amount = _money(service_charge)
    row.total_amount = _money(subtotal - discount + tax_amount + service_charge)
    row.balance_due = _money(row.total_amount - _money(row.paid_amount))
    if stations:
        statuses = {line.kitchen_status for line in row.lines}
        if statuses == {'held'}:
            row.kitchen_status = 'held'
        elif statuses == {'served'}:
            row.kitchen_status = 'served'
        elif statuses == {'ready'} or statuses <= {'ready', 'served'}:
            row.kitchen_status = 'ready'
        elif 'in_progress' in statuses:
            row.kitchen_status = 'in_progress'
        elif 'acknowledged' in statuses:
            row.kitchen_status = 'acknowledged'
        else:
            row.kitchen_status = 'queued'
    return row


def update_order(db: Session, order_id: int, payload: OrderUpdate, user_id: int | None = None):
    row = db.query(PosOrder).options(selectinload(PosOrder.lines), selectinload(PosOrder.payments), selectinload(PosOrder.register), selectinload(PosOrder.cashier)).filter(PosOrder.id == int(order_id)).with_for_update().populate_existing().first()
    if not row:
        raise ValueError('Order not found.')
    # Recheck the canonical state policy under the locked row: the API's
    # unlocked preflight is advisory and direct callers must be equally safe.
    assert_order_action(row.status, 'edit')
    if row.breakfast_reservation_id or payload.source_channel == 'canonical_breakfast':
        raise ValueError('Breakfast order pricing is fixed by its reservation; ask a supervisor to reconcile corrections.')
    data = payload.model_dump(exclude_unset=True)
    line_payloads = data.pop('lines', None)
    approved_by_user_id = data.pop('approved_by_user_id', None)
    for key, value in data.items():
        setattr(row, key, value)
    if line_payloads is not None:
        _rebuild_order_lines(db, row, line_payloads)
    db.add(row)
    if float(row.discount_amount or 0) > 0:
        _record_approval(db, approval_type='discount', entity_type='order', entity_id=row.id, requested_by_user_id=user_id, approved_by_user_id=approved_by_user_id, requested_reason='Order discount updated', request_details={'order_id': row.id, 'order_no': row.order_no, 'discount_amount': row.discount_amount}, required=True, commit=False)
    _audit_event(db, action='order.updated', entity_type='order', entity_id=row.id, user_id=user_id, details={'order_id': row.id, 'order_no': row.order_no, 'status': row.status, 'discount_amount': row.discount_amount}, commit=False)
    db.commit()
    row = db.query(PosOrder).options(selectinload(PosOrder.lines), selectinload(PosOrder.payments), selectinload(PosOrder.register), selectinload(PosOrder.cashier)).filter(PosOrder.id == row.id).first()
    _publish_kds_refresh(_order_stations(row), reason='ticket_updated', payload={'order_id': row.id, 'order_no': row.order_no})
    return _serialize_order(row, include_lines=True, db=db)


def list_orders(db: Session, status: str | None = None, session_id: int | None = None, q: str | None = None, business_date: str | None = None, limit: int = 200):
    query = db.query(PosOrder).options(
        selectinload(PosOrder.lines).selectinload(PosOrderLine.catalog_item),
        selectinload(PosOrder.payments),
        selectinload(PosOrder.register),
        selectinload(PosOrder.cashier),
        selectinload(PosOrder.refunds).selectinload(Refund.lines),
        selectinload(PosOrder.refunds).selectinload(Refund.payments),
        selectinload(PosOrder.refunds).selectinload(Refund.register),
        selectinload(PosOrder.refunds).selectinload(Refund.cashier),
        selectinload(PosOrder.refunds).selectinload(Refund.approved_by),
    ).order_by(PosOrder.id.desc())
    if status:
        query = query.filter(PosOrder.status == status)
    if session_id:
        query = query.filter(PosOrder.register_session_id == int(session_id))
    if business_date:
        query = query.filter(PosOrder.business_date == business_date)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            PosOrder.order_no.ilike(like)
            | PosOrder.guest_name.ilike(like)
            | PosOrder.service_area.ilike(like)
            | PosOrder.table_label.ilike(like)
            | PosOrder.note.ilike(like)
        )
    orders = query.limit(limit).all()
    if not orders:
        return []

    # Batch only the current page of order IDs. The previous serializer
    # executed a separate RoomChargePosting query for every order, which
    # caused 200+ SQL roundtrips in a typical list view.
    postings = db.query(RoomChargePosting).options(
        selectinload(RoomChargePosting.order),
        selectinload(RoomChargePosting.booking_snapshot),
        selectinload(RoomChargePosting.posted_by),
        selectinload(RoomChargePosting.created_by),
        selectinload(RoomChargePosting.selected_by),
    ).filter(
        RoomChargePosting.order_id.in_([order.id for order in orders])
    ).order_by(RoomChargePosting.id.asc()).all()
    postings_by_order: dict[int, list[RoomChargePosting]] = {}
    for posting in postings:
        postings_by_order.setdefault(posting.order_id, []).append(posting)
    return [
        _serialize_order(
            row, include_lines=True, db=db,
            room_charge_postings=postings_by_order.get(row.id, []),
        )
        for row in orders
    ]


def get_order(db: Session, order_id: int):
    row = db.query(PosOrder).options(
        selectinload(PosOrder.lines),
        selectinload(PosOrder.payments),
        selectinload(PosOrder.register),
        selectinload(PosOrder.cashier),
    ).filter(PosOrder.id == int(order_id)).first()
    if not row:
        raise ValueError('Order not found.')
    return _serialize_order(row, include_lines=True, db=db)



def list_in_house_bookings(db: Session, stay_date: str | None = None, room_number: str | None = None, q: str | None = None, active_only: bool = True, limit: int = 200):
    query = db.query(InHouseBookingSnapshot).order_by(InHouseBookingSnapshot.stay_date.desc(), InHouseBookingSnapshot.room_number.asc(), InHouseBookingSnapshot.id.desc())
    if active_only:
        query = query.filter(InHouseBookingSnapshot.is_active == True)
    if stay_date:
        query = query.filter(InHouseBookingSnapshot.stay_date == stay_date)
    if room_number:
        query = query.filter(InHouseBookingSnapshot.room_number.ilike(f"%{room_number.strip()}%"))
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            InHouseBookingSnapshot.room_number.ilike(like)
            | InHouseBookingSnapshot.guest_name.ilike(like)
            | InHouseBookingSnapshot.guest_label.ilike(like)
            | InHouseBookingSnapshot.beds24_booking_id.ilike(like)
        )
    return [_serialize_in_house_booking_snapshot(row) for row in query.limit(limit).all()]



def create_in_house_booking_snapshot(db: Session, payload: InHouseBookingSnapshotCreate):
    data = payload.model_dump()
    stay_date = str(data.get('stay_date') or '').strip()
    room_number = str(data.get('room_number') or '').strip()
    if not stay_date:
        raise ValueError('stay_date is required.')
    if not room_number:
        raise ValueError('room_number is required.')
    existing = db.query(InHouseBookingSnapshot).filter(
        InHouseBookingSnapshot.stay_date == stay_date,
        InHouseBookingSnapshot.room_number == room_number,
        InHouseBookingSnapshot.is_active == True,
    ).order_by(InHouseBookingSnapshot.id.desc()).first()
    if existing:
        for key, value in data.items():
            setattr(existing, key, value)
        booking_provider_identity.invalidate(existing, 'manually_edited')
        db.add(existing)
        db.commit()
        db.refresh(existing)
        return _serialize_in_house_booking_snapshot(existing)
    row = InHouseBookingSnapshot(**data)
    booking_provider_identity.invalidate(row, 'manual_snapshot')
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_in_house_booking_snapshot(row)



def update_in_house_booking_snapshot(db: Session, snapshot_id: int, payload: InHouseBookingSnapshotUpdate):
    row = db.get(InHouseBookingSnapshot, int(snapshot_id))
    if not row:
        raise ValueError('In-house booking snapshot not found.')
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(row, key, value)
    booking_provider_identity.invalidate(row, 'manually_edited')
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_in_house_booking_snapshot(row)



def list_room_charge_postings(db: Session, posting_status: str | None = None, stay_date: str | None = None, room_number: str | None = None, q: str | None = None, limit: int = 200):
    query = db.query(RoomChargePosting).options(
        selectinload(RoomChargePosting.order),
        selectinload(RoomChargePosting.booking_snapshot),
        selectinload(RoomChargePosting.posted_by),
        selectinload(RoomChargePosting.created_by),
        selectinload(RoomChargePosting.selected_by),
    ).order_by(RoomChargePosting.id.desc())
    if posting_status:
        query = query.filter(RoomChargePosting.posting_status == posting_status)
    if stay_date:
        query = query.filter(RoomChargePosting.booking_date == stay_date)
    if room_number:
        query = query.filter(RoomChargePosting.room_number.ilike(f"%{room_number.strip()}%"))
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            RoomChargePosting.room_number.ilike(like)
            | RoomChargePosting.guest_label.ilike(like)
            | RoomChargePosting.beds24_booking_id.ilike(like)
            | RoomChargePosting.beds24_posting_reference.ilike(like)
        )
    return [_serialize_room_charge_posting(row) for row in query.limit(limit).all()]



def get_room_charge_posting(db: Session, posting_id: int):
    row = db.query(RoomChargePosting).options(
        selectinload(RoomChargePosting.order),
        selectinload(RoomChargePosting.booking_snapshot),
        selectinload(RoomChargePosting.posted_by),
        selectinload(RoomChargePosting.created_by),
        selectinload(RoomChargePosting.selected_by),
    ).filter(RoomChargePosting.id == int(posting_id)).first()
    if not row:
        raise ValueError('Room charge posting not found.')
    return _serialize_room_charge_posting(row)



def update_room_charge_posting_status(db: Session, posting_id: int, payload: RoomChargePostingStatusUpdate, user_id: int | None = None, approved_by_user_id: int | None = None):
    row = db.query(RoomChargePosting).options(
        selectinload(RoomChargePosting.order),
        selectinload(RoomChargePosting.booking_snapshot),
        selectinload(RoomChargePosting.posted_by),
        selectinload(RoomChargePosting.created_by),
        selectinload(RoomChargePosting.selected_by),
    ).filter(RoomChargePosting.id == int(posting_id)).with_for_update().first()
    if not row:
        raise ValueError('Room charge posting not found.')
    status = str(payload.posting_status or '').strip().lower().replace(' ', '_')
    if status not in ROOM_CHARGE_STATUSES:
        raise ValueError('Unsupported room charge status.')
    previous_status = row.posting_status
    if status != previous_status:
        allowed_next = ALLOWED_ROOM_CHARGE_TRANSITIONS.get(previous_status, set())
        if status not in allowed_next:
            raise ValueError(f'Cannot change room charge from {_room_charge_status_label(previous_status)} to {_room_charge_status_label(status)}.')
    if manual_room_posting_assertion.preserve_existing(db, row, payload, status, user_id):
        return {**_serialize_room_charge_posting(row), 'manual_assertion_state': 'unverified_queued'}
    assertion, hold_reason = (None, None)
    if status == 'posted_to_beds24' and previous_status != status:
        assertion, hold_reason = manual_room_posting_assertion.prepare(db, row, payload, user_id)
    row.posting_status = status
    if payload.beds24_posting_reference is not None:
        row.beds24_posting_reference = _clean_text(payload.beds24_posting_reference)
    if payload.note is not None:
        row.note = _clean_text(payload.note)
    if payload.dispute_note is not None:
        row.dispute_note = _clean_text(payload.dispute_note)
    if payload.bill_to is not None:
        row.bill_to = _clean_text(payload.bill_to)
    if payload.rejected_reason is not None:
        row.rejected_reason = _clean_text(payload.rejected_reason)
    if status == 'posted_to_beds24':
        row.posted_to_beds24_at_text = _clean_text(payload.posted_to_beds24_at) or now_iso()
        row.posted_by_user_id = user_id
    elif payload.posted_to_beds24_at is not None:
        row.posted_to_beds24_at_text = _clean_text(payload.posted_to_beds24_at)
    if status == 'settled_at_frontdesk':
        row.settled_at_frontdesk_at_text = now_iso()
        row.payment_date = _clean_text(payload.payment_date) or today_iso()
        row.later_payment_status = _clean_text(payload.later_payment_status) or 'settled'
    elif status in {'posted_to_beds24', 'pending_frontdesk_post', 'rejected', 'disputed', 'written_off', 'cancelled'}:
        # Settlement fields are intentionally ignored outside settlement actions.
        pass
    db.add(row)
    approval = None
    if status == 'disputed':
        approval = _record_approval(db, approval_type='room_charge_dispute', entity_type='room_charge_posting', entity_id=row.id, requested_by_user_id=user_id, approved_by_user_id=approved_by_user_id, requested_reason=row.dispute_note or 'Room charge disputed', request_details={'room_charge_posting_id': row.id, 'order_id': row.order_id, 'previous_status': previous_status, 'posting_status': status}, required=True, commit=False)
    elif status == 'written_off':
        approval = _record_approval(db, approval_type='room_charge_write_off', entity_type='room_charge_posting', entity_id=row.id, requested_by_user_id=user_id, approved_by_user_id=approved_by_user_id, requested_reason=row.note or 'Room charge write-off', request_details={'room_charge_posting_id': row.id, 'order_id': row.order_id, 'previous_status': previous_status, 'posting_status': status}, required=True, commit=False)
    if status == 'posted_to_beds24':
        _audit_event(db, action='room_charge.marked_posted_manually', entity_type='room_charge_posting', entity_id=row.id, user_id=user_id, details={'room_charge_posting_id': row.id, 'order_id': row.order_id, 'beds24_posting_reference': row.beds24_posting_reference}, commit=False)
    elif status == 'rejected':
        _audit_event(db, action='room_charge.rejected', entity_type='room_charge_posting', entity_id=row.id, user_id=user_id, details={'room_charge_posting_id': row.id, 'order_id': row.order_id, 'rejected_reason': row.rejected_reason}, commit=False)
    elif status == 'disputed':
        _audit_event(db, action='room_charge.disputed', entity_type='room_charge_posting', entity_id=row.id, user_id=user_id, details={'room_charge_posting_id': row.id, 'order_id': row.order_id, 'dispute_note': row.dispute_note, 'approval_id': approval.get('id') if approval else None}, commit=False)
    elif status == 'written_off':
        _audit_event(db, action='room_charge.written_off', entity_type='room_charge_posting', entity_id=row.id, user_id=user_id, details={'room_charge_posting_id': row.id, 'order_id': row.order_id, 'note': row.note, 'approval_id': approval.get('id') if approval else None}, commit=False)
    if status == 'settled_at_frontdesk':
        _audit_event(db, action='room_charge.settlement_updated', entity_type='room_charge_posting', entity_id=row.id, user_id=user_id, details={'room_charge_posting_id': row.id, 'order_id': row.order_id, 'posting_status': status, 'later_payment_status': row.later_payment_status, 'payment_date': row.payment_date}, commit=False)
    if previous_status == 'disputed' and status != 'disputed':
        _audit_event(db, action='room_charge.dispute_resolved', entity_type='room_charge_posting', entity_id=row.id, user_id=user_id, details={'room_charge_posting_id': row.id, 'order_id': row.order_id, 'from_status': previous_status, 'to_status': status}, commit=False)
    if assertion:
        try:
            # Unique reference/event collision must not rewrite the immutable
            # assertion or roll back the legacy manual status itself.
            with db.begin_nested():
                create_outbox_event(
                    db, aggregate_type='room_charge_posting', aggregate_id=row.id,
                    event_type=manual_room_posting_assertion.EVENT, payload=assertion,
                    idempotency_key=manual_room_posting_assertion.key_for(assertion),
                )
        except (IntegrityError, ValueError):
            assertion, hold_reason = None, 'assertion_reference_already_used'
    if assertion or hold_reason:
        _audit_event(db, action='room_charge.manual_assertion_queued' if assertion else 'room_charge.manual_assertion_held',
                     entity_type='room_charge_posting', entity_id=row.id, user_id=user_id,
                     details={'state': 'unverified' if assertion else 'held', 'reason': hold_reason}, commit=False)
    db.commit()
    row = db.query(RoomChargePosting).options(
        selectinload(RoomChargePosting.order),
        selectinload(RoomChargePosting.booking_snapshot),
        selectinload(RoomChargePosting.posted_by),
        selectinload(RoomChargePosting.created_by),
        selectinload(RoomChargePosting.selected_by),
    ).filter(RoomChargePosting.id == row.id).first()
    result = _serialize_room_charge_posting(row)
    if assertion or hold_reason:
        result['manual_assertion_state'] = 'unverified_queued' if assertion else 'held'
        if hold_reason:
            result['manual_assertion_reason'] = hold_reason
    return result


def set_order_status(db: Session, order_id: int, status: str, user_id: int | None = None):
    row = db.query(PosOrder).options(selectinload(PosOrder.lines), selectinload(PosOrder.payments), selectinload(PosOrder.register), selectinload(PosOrder.cashier)).filter(PosOrder.id == int(order_id)).with_for_update().populate_existing().first()
    if not row:
        raise ValueError('Order not found.')
    # This service must never provide a shortcut to "paid", "voided", or
    # other terminal statuses. It is exclusively the hold/resume workflow.
    requested_status = str(status or '').strip().lower()
    if requested_status not in {'held', 'draft'}:
        raise ValueError('Only hold and resume order status transitions are supported.')
    assert_order_action(row.status, 'hold' if requested_status == 'held' else 'resume')
    row.status = requested_status
    db.add(row)
    db.commit()
    _audit_event(db, action='order.status_updated', entity_type='order', entity_id=row.id, user_id=user_id, details={'order_id': row.id, 'order_no': row.order_no, 'status': status})
    _publish_kds_refresh(_order_stations(row), reason='ticket_status_updated', payload={'order_id': row.id, 'order_no': row.order_no, 'status': status})
    return _serialize_order(row, include_lines=True, db=db)


def transfer_order_table(db: Session, order_id: int, target_table_label: str, target_service_area: str | None = None, user_id: int | None = None):
    row = db.query(PosOrder).options(selectinload(PosOrder.lines), selectinload(PosOrder.payments), selectinload(PosOrder.register), selectinload(PosOrder.cashier)).filter(PosOrder.id == int(order_id)).with_for_update().first()
    if not row:
        raise ValueError('Order not found.')
    if row.status not in ACTIVE_TABLE_ORDER_STATUSES:
        raise ValueError('Only active unpaid table orders can be transferred.')
    target = (target_table_label or '').strip()
    target_area = _clean_text(target_service_area) or row.service_area
    if not target:
        raise ValueError('target_table_label is required.')
    occupied_query = db.query(PosOrder).filter(
        PosOrder.id != row.id,
        PosOrder.table_label == target,
        PosOrder.status.in_(sorted(ACTIVE_TABLE_ORDER_STATUSES)),
    )
    if target_area:
        occupied_query = occupied_query.filter(PosOrder.service_area == target_area)
    occupied = occupied_query.with_for_update().first()
    if occupied:
        area_label = f'{target_area} · ' if target_area else ''
        raise ValueError(f'Table {area_label}{target} already has an active order. Use merge instead.')
    previous = row.table_label
    previous_area = row.service_area
    row.service_area = target_area
    row.table_label = target
    from_label = f'{previous_area} · {previous}' if previous_area and previous else (previous or 'unassigned')
    to_label = f'{target_area} · {target}' if target_area else target
    row.note = f'{row.note or ""}\nTransferred from {from_label} to {to_label}.'.strip()
    db.add(row)
    db.commit()
    _audit_event(db, action='order.table_transferred', entity_type='order', entity_id=row.id, user_id=user_id, details={'order_id': row.id, 'order_no': row.order_no, 'from_service_area': previous_area, 'from_table': previous, 'to_service_area': target_area, 'to_table': target})
    return get_order(db, row.id)


def merge_order_table(db: Session, order_id: int, target_table_label: str, target_service_area: str | None = None, user_id: int | None = None):
    source = db.query(PosOrder).options(selectinload(PosOrder.lines), selectinload(PosOrder.payments), selectinload(PosOrder.refunds)).filter(PosOrder.id == int(order_id)).with_for_update().first()
    if not source:
        raise ValueError('Order not found.')
    if source.breakfast_reservation_id:raise ValueError('Breakfast reservations cannot merge with another ticket.')
    if source.status not in ACTIVE_TABLE_ORDER_STATUSES:
        raise ValueError('Only active unpaid table orders can be merged.')
    if source.status == 'folio_pending' or float(source.paid_amount or 0) > 0 or source.payments:
        raise ValueError('Partially paid orders cannot be merged. Refund or settle first.')
    if source.refunds:
        raise ValueError('Orders with refund records cannot be merged.')
    if _get_room_charge_postings_for_order(db, source.id):
        raise ValueError('Orders with room-charge postings cannot be merged.')
    target_label = (target_table_label or '').strip()
    target_area = _clean_text(target_service_area) or source.service_area
    target_query = db.query(PosOrder).options(selectinload(PosOrder.lines), selectinload(PosOrder.payments), selectinload(PosOrder.register), selectinload(PosOrder.cashier)).filter(
        PosOrder.id != source.id,
        PosOrder.table_label == target_label,
        PosOrder.status.in_(sorted(ACTIVE_TABLE_ORDER_STATUSES)),
    )
    if target_area:
        target_query = target_query.filter(PosOrder.service_area == target_area)
    target = target_query.with_for_update().first()
    if not target:
        area_label = f'{target_area} · ' if target_area else ''
        raise ValueError(f'Table {area_label}{target_label or "(blank)"} does not have an active order to merge into.')
    if target.breakfast_reservation_id:raise ValueError('Breakfast reservations cannot merge with another ticket.')
    if target.register_session_id != source.register_session_id:
        raise ValueError('Orders must be in the same register session before merging.')

    source_label = source.table_label
    for line in list(source.lines or []):
        line.order = target
        db.add(line)
    db.flush()
    subtotal = Decimal('0')
    discount = Decimal('0')
    tax_amount = Decimal('0')
    service_charge = Decimal('0')
    for line in target.lines or []:
        catalog = db.get(CatalogItem, int(line.catalog_item_id))
        if not catalog:
            raise ValueError(f'Catalog item {line.catalog_item_id} not found.')
        _price, tax_rate, service_rate = _validated_catalog_financials(catalog)
        gross = _validated_money(_validated_quantity(line.quantity) * _validated_money(line.unit_price, 'Line price'), 'Line gross')
        line_discount = _validated_money(line.discount_amount, 'Line discount')
        if line_discount > gross:
            raise ValueError('Line discount cannot exceed the line gross amount.')
        net = _validated_money(gross - line_discount, 'Line net')
        subtotal += gross
        discount += line_discount
        tax_amount += net * tax_rate
        service_charge += net * service_rate
    target.subtotal_amount = _money(subtotal)
    target.discount_amount = _money(discount)
    target.tax_amount = _money(tax_amount)
    target.service_charge_amount = _money(service_charge)
    target.total_amount = _money(subtotal - discount + tax_amount + service_charge)
    target.balance_due = _money(target.total_amount - _money(target.paid_amount))
    if source.seat_count:
        target.seat_count = int(target.seat_count or 0) + int(source.seat_count or 0)
    merge_from_label = f'{source.service_area} · {source_label}' if source.service_area and source_label else (source_label or 'unassigned')
    merge_note = f'Merged order {source.order_no} from {merge_from_label}'
    if source.guest_name:
        merge_note += f' · Guest/group: {source.guest_name}'
    if source.seat_count:
        merge_note += f' · Pax: {source.seat_count}'
    target.note = f'{target.note or ""}\n{merge_note}.'.strip()
    source.status = 'merged'
    source.kitchen_status = 'merged'
    source.void_reason = None
    target_to_label = f'{target.service_area} · {target_label}' if target.service_area and target_label else target_label
    source.note = f'{source.note or ""}\nMerged into {target.order_no} at {target_to_label}.'.strip()
    db.add(target)
    db.add(source)
    db.commit()
    _audit_event(db, action='order.table_merged', entity_type='order', entity_id=target.id, user_id=user_id, details={'source_order_id': source.id, 'source_order_no': source.order_no, 'source_service_area': source.service_area, 'source_table': source_label, 'source_guest_name': source.guest_name, 'source_seat_count': source.seat_count, 'target_order_id': target.id, 'target_order_no': target.order_no, 'target_service_area': target.service_area, 'target_table': target_label})
    return get_order(db, target.id)


def pay_order(db: Session, order_id: int, payload: OrderPayPayload, user_id: int | None = None, *, commit: bool = True):
    row = db.query(PosOrder).options(selectinload(PosOrder.lines), selectinload(PosOrder.payments), selectinload(PosOrder.register), selectinload(PosOrder.session)).filter(PosOrder.id == int(order_id)).with_for_update().populate_existing().first()
    if not row:
        raise ValueError('Order not found.')
    if row.status not in ACTIVE_TABLE_ORDER_STATUSES:
        raise ValueError('This order cannot be paid.')
    if not row.lines:
        raise ValueError('Order must have at least one line before payment.')
    payments = payload.payments or []
    if not payments:
        raise ValueError('At least one payment line is required.')

    # Recalculate against the latest locked order, not an API preflight snapshot.
    # A concurrent cashier edit must never produce a paid order with missing or
    # excess tender, even when this service is called directly by another job.
    order_total = _validated_money(row.total_amount, 'Order total')
    if order_total <= 0:
        raise ValueError('Order total must be greater than zero before payment.')
    applied_total = Decimal('0')
    for payment in payments:
        applied_amount = _validated_money(payment.amount_applied, 'Payment amount')
        if applied_amount <= 0:
            raise ValueError('Payment amount_applied must be greater than zero.')
        applied_total += applied_amount
    if applied_total != order_total:
        raise ValueError('Payment applied total must exactly equal the current order total. Refresh the order before checkout.')
    # The API preflight is advisory: settlement must enforce every cashier
    # tender rule again on the authoritative row *after* acquiring its lock.
    # Direct callers and concurrent edits must not bypass exact cents,
    # received-cash minimums, non-cash equality, references or room identity.
    # Keep this before clearing existing payments or creating downstream rows.
    validate_payment_control(
        {'status': row.status, 'total_amount': order_total}, payments,
    )

    db.query(RoomChargePosting).filter(RoomChargePosting.order_id == row.id).delete(synchronize_session=False)
    row.payments.clear()
    db.flush()

    total_covered = Decimal('0')
    immediate_settlement_total = Decimal('0')
    folio_pending_total = Decimal('0')
    tender_labels = []

    for payment in payments:
        tender = _normalize_tender_type(payment.tender_type)
        if not tender:
            raise ValueError('Payment tender_type is required.')
        if tender not in TENDER_SETTLEMENT_META:
            raise ValueError(f'Unsupported tender type: {tender}.')

        amount_applied = _money(payment.amount_applied)
        if amount_applied <= 0:
            raise ValueError('Payment amount_applied must be greater than zero.')

        meta = _tender_meta(tender)
        payment_account_id = payment.accounting_financial_account_id
        if tender == 'cash':
            payment_account_id = payment_account_id or row.register.accounting_financial_account_id
        if meta['requires_account'] and not payment_account_id:
            raise ValueError(meta['validation_error'])

        if tender == 'room_charge':
            if row.breakfast_reservation_id:
                snap=db.query(InHouseBookingSnapshot).filter_by(id=payment.room_charge_booking_snapshot_id).with_for_update().first()
                if (not snap or snap.source!='accounting_booking_sync' or not snap.is_active or snap.stay_date!=row.business_date
                    or snap.beds24_booking_id!=row.breakfast_booking_key):
                    raise ValueError('Breakfast room charge requires the same verified booking as the breakfast reservation.')
                if (payment.room_charge_beds24_booking_id not in (None, '', snap.beds24_booking_id)
                    or payment.room_charge_room_number not in (None, '', snap.room_number)
                    or payment.room_charge_booking_date not in (None, '', snap.stay_date)
                    or payment.room_charge_service_date not in (None, '', row.business_date)):
                    raise ValueError('Breakfast room charge details cannot override the verified booking.')
            amount_received = _money(payment.amount_received)
            change_given = Decimal('0')
            payment_account_id = None
            folio_pending_total += amount_applied
        else:
            amount_received = _money(payment.amount_received if payment.amount_received is not None else amount_applied)
            change_given = _money(max(amount_received - amount_applied, Decimal('0'))) if tender == 'cash' else Decimal('0')
            immediate_settlement_total += amount_applied

        payment_row = PosOrderPayment(
            tender_type=tender,
            amount_applied=amount_applied,
            amount_received=amount_received,
            change_given=change_given,
            reference_no=payment.reference_no,
            note=payment.note,
            is_cash=(tender == 'cash'),
            accounting_financial_account_id=payment_account_id,
        )
        row.payments.append(payment_row)
        db.flush()
        if tender == 'room_charge':
            _build_room_charge_posting(db, row, payment_row, payment, user_id=user_id)
        total_covered += amount_applied
        tender_labels.append(tender)

    row.paid_amount = _money(immediate_settlement_total)
    row.balance_due = _money(max(_money(row.total_amount) - total_covered, Decimal('0')))
    if row.balance_due > Decimal('0.009'):
        raise ValueError('Payment total is lower than order total.')
    row.primary_tender = tender_labels[0] if len(set(tender_labels)) == 1 else 'mixed'
    row.status = 'folio_pending' if folio_pending_total > Decimal('0.009') else 'paid'
    # Payment does not reset physical kitchen progress.
    if payload.note:
        row.note = payload.note
    db.add(row)
    db.flush()

    row = db.query(PosOrder).options(selectinload(PosOrder.lines), selectinload(PosOrder.payments), selectinload(PosOrder.register), selectinload(PosOrder.cashier)).filter(PosOrder.id == row.id).first()

    for payment in row.payments:
        payment_payload = _serialize_order(row, include_lines=True, db=db)
        payment_payload['payment'] = {
            'id': payment.id,
            'tender_type': payment.tender_type,
            'amount_applied': payment.amount_applied,
            'amount_received': payment.amount_received,
            'change_given': payment.change_given,
            'reference_no': payment.reference_no,
            'note': payment.note,
            'accounting_financial_account_id': payment.accounting_financial_account_id,
            **_payment_settlement_snapshot(payment),
        }
        if payment.is_cash and payment.amount_applied > 0:
            create_cash_movement(
                db,
                CashMovementCreate(
                    register_session_id=row.register_session_id,
                    direction='in',
                    movement_type='cash_sale',
                    category='Cash Sale',
                    amount=payment.amount_applied,
                    note=f'Cash payment for {row.order_no}',
                    reference_no=payment.reference_no or row.order_no,
                    accounting_financial_account_id=payment.accounting_financial_account_id or row.register.accounting_financial_account_id,
                ),
                approved_by_user_id=user_id,
                source_order_id=row.id,
                create_outbox=True,
                commit=False,
            )
        elif _normalize_tender_type(payment.tender_type) in FOLIO_PENDING_TENDERS and payment.amount_applied > 0:
            posting = next((item for item in (payment_payload.get('room_charge_postings') or []) if int(item.get('order_payment_id') or 0) == int(payment.id)), None)
            if posting:
                # Keep the original native identity privately on this immutable
                # positive source event, not on staff-facing order serialization.
                # Missing/legacy identity remains unavailable; never backfill.
                snapshot = db.get(InHouseBookingSnapshot, posting.get('booking_snapshot_id')) if posting.get('booking_snapshot_id') else None
                original_identity = booking_provider_identity.snapshot_identity(snapshot) if snapshot else None
                request_payload = {'order': payment_payload, 'room_charge_posting': posting}
                if original_identity and original_identity.get('state') == 'mirrored_identity':
                    request_payload['original_provider_identity'] = original_identity
                create_outbox_event(
                    db,
                    aggregate_type='room_charge_posting',
                    aggregate_id=posting['id'],
                    event_type='room_charge.request_created',
                    payload=request_payload,
                    idempotency_key=f"room_charge.request_created:{posting['id']}",
                )
        elif payment.amount_applied > 0:
            # This is a new receipt event. Keep the canonical source order
            # separate from payment.id; Accounting reads linked_record_id from
            # order_id. Do not enrich already-persisted legacy payloads on retry.
            payment_payload['order_id'] = row.id
            create_outbox_event(
                db,
                aggregate_type='order_payment',
                aggregate_id=payment.id,
                event_type='payment.collected',
                payload=payment_payload,
                idempotency_key=f'payment.collected:{payment.id}',
            )

    create_outbox_event(
        db,
        aggregate_type='order',
        aggregate_id=row.id,
        event_type='order.finalized',
        payload=_serialize_order(row, include_lines=True, db=db),
    )
    _audit_event(db, action='order.finalized', entity_type='order', entity_id=row.id, user_id=user_id, details={'order_id': row.id, 'order_no': row.order_no, 'status': row.status, 'settlement_state': _order_settlement_state(row)}, commit=False)
    if commit:
        db.commit()
    else:
        db.flush()
    result = _serialize_order(row, include_lines=True, db=db)
    if commit:
        publish_order_kds_refresh(result)
    return result


def _refund_no_from_id(refund_id: int, business_date: str):
    ymd = (business_date or today_iso()).replace('-', '')
    return f'RFD-{ymd}-{int(refund_id):06d}'


def _approval_user_for_refund(db: Session, approved_by_user_id: int | None, *, commit: bool = True):
    if not approved_by_user_id:
        raise ValueError('A manager approval is required before a refund can be processed.')
    approved_user = db.get(__import__('app.models.entities', fromlist=['User']).User, int(approved_by_user_id))
    if not approved_user or not approved_user.is_active:
        raise ValueError('Approving user not found.')
    role_codes = {link.role.code for link in getattr(approved_user, 'user_roles', []) if getattr(link, 'role', None)}
    permission_keys = set(get_user_permission_keys(db, approved_user, commit=commit))
    if approved_user.role not in {'owner', 'manager'} and not ({'owner', 'manager'} & role_codes) and 'orders.void' not in permission_keys and '*' not in permission_keys:
        raise ValueError('Refund approval requires an owner or manager account.')
    return approved_user


def list_refunds(db: Session, order_id: int):
    rows = db.query(Refund).options(
        selectinload(Refund.lines),
        selectinload(Refund.payments),
        selectinload(Refund.order),
        selectinload(Refund.register),
        selectinload(Refund.cashier),
        selectinload(Refund.approved_by),
    ).filter(Refund.order_id == int(order_id)).order_by(Refund.id.desc()).all()
    return [_serialize_refund(row, include_details=True) for row in rows]


def create_refund(db: Session, order_id: int, payload: RefundCreate, cashier_user_id: int | None = None, *, commit: bool = True):
    row = db.query(PosOrder).options(
        selectinload(PosOrder.lines),
        selectinload(PosOrder.payments),
        selectinload(PosOrder.register),
        selectinload(PosOrder.cashier),
        selectinload(PosOrder.refunds).selectinload(Refund.lines),
        selectinload(PosOrder.refunds).selectinload(Refund.payments),
    ).filter(PosOrder.id == int(order_id)).with_for_update().first()
    if not row:
        raise ValueError('Order not found.')
    if row.status not in {'paid', 'folio_pending'}:
        raise ValueError('Only orders that have been paid or are folio pending can be refunded.')

    approved_user = _approval_user_for_refund(db, payload.approved_by_user_id, commit=commit)

    refunded_total_existing = _money(sum((_money(refund.refunded_amount) for refund in (row.refunds or [])), Decimal('0')))
    refundable_remaining = _money(max(_money(row.total_amount) - refunded_total_existing, Decimal('0')))
    if refundable_remaining < MONEY_QUANTUM:
        raise ValueError('This order has already been fully refunded.')

    refunded_qty_by_line: dict[int, Decimal] = {}
    refunded_tender_by_type: dict[str, Decimal] = {}
    for refund in (row.refunds or []):
        for line in (refund.lines or []):
            if line.order_line_id:
                refunded_qty_by_line[line.order_line_id] = _quantity(
                    refunded_qty_by_line.get(line.order_line_id, Decimal('0')) + _quantity(line.quantity)
                )
        for payment in (refund.payments or []):
            key = (payment.tender_type or '').strip().lower()
            refunded_tender_by_type[key] = _money(
                refunded_tender_by_type.get(key, Decimal('0')) + _money(payment.amount)
            )

    refund_mode, refund_lines_payload, refund_amount = prepare_refund_line_plan(
        row, payload, refunded_qty_by_line, refundable_remaining,
    )

    allocations, room_charge_reversals = allocate_refund_tenders(
        db, row, payload, refund_amount, refunded_tender_by_type,
    )

    if row.source_channel == 'after_hours' and any(alloc['is_cash'] and alloc['amount'] > 0 for alloc in allocations):
        # The original sale session is the only drawer this refund contract
        # currently records. Do not backdate cash out or recalculate a signed-off
        # shift after midnight/close. An actual later-day paying drawer requires
        # a separate, owner-reviewed custody and Accounting reversal contract.
        original = db.query(RegisterSession).options(selectinload(RegisterSession.register)).filter(
            RegisterSession.id == row.register_session_id,
        ).with_for_update().populate_existing().first()
        if (not original or original.status != 'open' or original.business_date != today_iso()
                or original.register_id != row.register_id or not original.opened_by_user_id
                or not original.register or not original.register.is_active
                or not original.register.accounting_financial_account_id
                or any(payment.is_cash and payment.accounting_financial_account_id != original.register.accounting_financial_account_id
                       for payment in row.payments)
                or any(alloc['is_cash'] and alloc['accounting_financial_account_id'] != original.register.accounting_financial_account_id
                       for alloc in allocations)):
            raise ValueError('After-hours cash refund requires owner drawer review. The original shift is closed, stale, or its drawer is no longer verified. Do not pay cash or re-enter the sale. Ask the owner to confirm the current paying drawer and review the reversal in Accounting.')

    refund_row = Refund(
        refund_uuid=str(uuid.uuid4()),
        refund_no=f'PENDING-{uuid.uuid4()}',
        order_id=row.id,
        register_session_id=row.register_session_id,
        register_id=row.register_id,
        cashier_user_id=cashier_user_id,
        approved_by_user_id=approved_user.id,
        refund_mode=refund_mode,
        reason_code=payload.reason_code,
        reason_text=payload.reason_text,
        note=payload.note,
        subtotal_amount=refund_amount,
        refunded_amount=refund_amount,
    )
    db.add(refund_row)
    db.flush()
    refund_row.refund_no = _refund_no_from_id(refund_row.id, row.business_date)

    for line in refund_lines_payload:
        refund_row.lines.append(RefundLine(**line))

    kitchen_changed = False
    refunded_qty_after = dict(refunded_qty_by_line)
    for refund_line in refund_lines_payload:
        source_line_id = refund_line.get('order_line_id')
        if not source_line_id:
            continue
        refunded_qty_after[source_line_id] = _quantity(
            refunded_qty_after.get(source_line_id, Decimal('0')) + _quantity(refund_line.get('quantity'))
        )
    for source_line in (row.lines or []):
        remaining_qty = max(
            _quantity(source_line.quantity) - refunded_qty_after.get(source_line.id, Decimal('0')),
            Decimal('0'),
        )
        if remaining_qty <= QUANTITY_QUANTUM and source_line.kitchen_status not in {'voided', 'cancelled', 'served'}:
            source_line.kitchen_status = 'voided'
            source_line.item_readiness = 'not_ready'
            source_line.ready_quantity = 0
            db.add(source_line)
            kitchen_changed = True
    if refundable_remaining - refund_amount < MONEY_QUANTUM and row.kitchen_status not in {'voided', 'cancelled', 'served'}:
        row.kitchen_status = 'voided'
        db.add(row)
        kitchen_changed = True
    for alloc in allocations:
        refund_payment = RefundPayment(
            tender_type=alloc['tender_type'],
            amount=alloc['amount'],
            reference_no=alloc['reference_no'],
            note=alloc['note'],
            is_cash=alloc['is_cash'],
            accounting_financial_account_id=alloc['accounting_financial_account_id'],
        )
        refund_row.payments.append(refund_payment)
    
    # Handle room charge reversals
    for reversal in room_charge_reversals:
        original_posting = db.query(RoomChargePosting).filter(RoomChargePosting.id == reversal['original_posting_id']).first()
        if original_posting:
            # Create reversal posting
            reversal_posting = RoomChargePosting(
                posting_uuid=str(uuid.uuid4()),
                order_id=row.id,
                order_payment_id=None,
                booking_snapshot_id=original_posting.booking_snapshot_id,
                posting_status='pending_frontdesk_post',  # Reversal needs front desk action
                charge_amount=-abs(reversal['amount']),  # Negative amount for reversal
                service_type=original_posting.service_type,
                service_date=original_posting.service_date,
                booking_date=original_posting.booking_date,
                room_number=original_posting.room_number,
                guest_label=original_posting.guest_label,
                beds24_booking_id=original_posting.beds24_booking_id,
                order_source=original_posting.order_source,
                bill_to=original_posting.bill_to,
                note=f"Refund reversal: {reversal['note'] or reversal['reason']}",
                beds24_posting_reference=None,  # Will be set when posted
                later_payment_status='reversal_pending',
                rejected_reason=None,
                dispute_note=None,
                payment_date=row.business_date,
                created_by_user_id=approved_user.id,
            )
            db.add(reversal_posting)
            db.flush()  # To get the id
            
            # Create outbox event for the reversal posting
            reversal_payload = {
                'order': _serialize_order(row, include_lines=True, db=db),
                'room_charge_posting': _serialize_room_charge_posting(reversal_posting),
                'reverses_source_type': 'pos_room_charge',
                'reverses_source_id': original_posting.id,
            }
            create_outbox_event(
                db,
                aggregate_type='room_charge_posting',
                aggregate_id=reversal_posting.id,
                event_type='room_charge.request_created',
                payload=reversal_payload,
                idempotency_key=f"room_charge.request_created:{reversal_posting.id}",
            )
            
            # Create refund payment record for tracking
            refund_payment = RefundPayment(
                tender_type='room_charge',
                amount=reversal['amount'],
                reference_no=f"Reversal of {original_posting.posting_uuid}",
                note=f"Room charge reversal: {reversal['note'] or reversal['reason']}",
                is_cash=False,
                accounting_financial_account_id=None,
            )
            refund_row.payments.append(refund_payment)

    db.add(refund_row)
    approval = _record_approval(db, approval_type='refund', entity_type='refund', entity_id=refund_row.id, requested_by_user_id=cashier_user_id, approved_by_user_id=approved_user.id, requested_reason=payload.reason_text or payload.reason_code or 'Refund processed', request_details={'refund_id': refund_row.id, 'order_id': row.id, 'refund_mode': refund_mode, 'refunded_amount': refund_amount}, required=True, commit=False)
    _audit_event(db, action='refund.created', entity_type='refund', entity_id=refund_row.id, user_id=cashier_user_id, details={'refund_id': refund_row.id, 'order_id': row.id, 'order_no': row.order_no, 'refunded_amount': refund_amount, 'approval_id': approval.get('id') if approval else None}, commit=False)
    if commit:
        db.commit()
    else:
        db.flush()
    db.refresh(refund_row)

    refund_row = db.query(Refund).options(
        selectinload(Refund.lines),
        selectinload(Refund.payments),
        selectinload(Refund.order),
        selectinload(Refund.register),
        selectinload(Refund.cashier),
        selectinload(Refund.approved_by),
    ).filter(Refund.id == refund_row.id).first()

    for payment in refund_row.payments:
        if payment.tender_type == 'room_charge':
            # Room charge reversals are handled via room_charge.request_created events, not payment.refunded
            continue
        if payment.is_cash and payment.amount > 0:
            create_cash_movement(
                db,
                CashMovementCreate(
                    register_session_id=refund_row.register_session_id,
                    direction='out',
                    movement_type='refund',
                    category='Refund',
                    amount=payment.amount,
                    note=f'Refund {refund_row.refund_no} for {row.order_no}',
                    reference_no=payment.reference_no or refund_row.refund_no,
                    accounting_financial_account_id=payment.accounting_financial_account_id or row.register.accounting_financial_account_id,
                ),
                approved_by_user_id=approved_user.id,
                source_order_id=row.id,
                create_outbox=True,
                commit=commit,
            )
        else:
            payment_payload = _serialize_refund(refund_row, include_details=True)
            payment_payload['payment'] = {
                'id': payment.id,
                'tender_type': payment.tender_type,
                'amount': payment.amount,
                'reference_no': payment.reference_no,
                'note': payment.note,
                'accounting_financial_account_id': payment.accounting_financial_account_id,
            }
            create_outbox_event(
                db,
                aggregate_type='refund_payment',
                aggregate_id=payment.id,
                event_type='payment.refunded',
                payload=payment_payload,
                idempotency_key=f'payment.refunded:{payment.id}',
            )

    if commit:
        db.commit()
    else:
        db.flush()
    if kitchen_changed and commit:
        _publish_kds_refresh(_order_stations(row), reason='ticket_cancelled', payload={'order_id': row.id, 'order_no': row.order_no, 'refund_id': refund_row.id})
    return _serialize_refund(refund_row, include_details=True)


def void_order(db: Session, order_id: int, reason: str, user_id: int | None = None, approved_by_user_id: int | None = None, *, commit: bool = True):
    row = db.query(PosOrder).options(selectinload(PosOrder.payments), selectinload(PosOrder.register), selectinload(PosOrder.lines), selectinload(PosOrder.cashier)).filter(PosOrder.id == int(order_id)).with_for_update().populate_existing().first()
    if not row:
        raise ValueError('Order not found.')
    if row.breakfast_reservation_id and any(line.kitchen_status in {'acknowledged','in_progress','ready','served'} or line.prep_started_at_text or line.ready_at_text or line.served_at_text for line in row.lines):
        raise ValueError('Kitchen has started this breakfast. Use a manager-reviewed refund/correction; do not reverse the physical meal or release the guest slot.')
    if row.status == 'voided':
        raise ValueError('Order is already voided.')
    # Do not void merged, refunded, cancelled or closed records through a
    # direct service call; the locked policy matches the API authorization.
    assert_order_action(row.status, 'void')
    approval = _record_approval(db, approval_type='void', entity_type='order', entity_id=row.id, requested_by_user_id=user_id, approved_by_user_id=approved_by_user_id, requested_reason=reason, request_details={'order_id': row.id, 'order_no': row.order_no}, required=True, commit=False)
    if row.breakfast_reservation_id:
        from app.services.breakfast_preparation import void_tasks
        void_tasks(db,row,user_id)
    row.status = 'voided'
    row.void_reason = reason
    row.kitchen_status = 'voided'
    db.add(row)
    create_outbox_event(
        db,
        aggregate_type='order',
        aggregate_id=row.id,
        event_type='order.voided',
        payload={
            **_serialize_order(row, include_lines=True, db=db),
            'reason': reason,
        },
    )
    _audit_event(db, action='order.voided', entity_type='order', entity_id=row.id, user_id=user_id, details={'order_id': row.id, 'order_no': row.order_no, 'reason': reason, 'approval_id': approval.get('id') if approval else None}, commit=False)
    db.flush()
    for payment in row.payments:
        if payment.is_cash and payment.amount_applied > 0:
            create_cash_movement(
                db,
                CashMovementCreate(
                    register_session_id=row.register_session_id,
                    direction='out',
                    movement_type='refund',
                    category='Order Void Refund',
                    amount=payment.amount_applied,
                    note=f'Voided order {row.order_no}: {reason}',
                    reference_no=payment.reference_no or row.order_no,
                    accounting_financial_account_id=payment.accounting_financial_account_id or row.register.accounting_financial_account_id,
                ),
                approved_by_user_id=user_id,
                source_order_id=row.id,
                create_outbox=True,
                commit=False,
            )
    if commit:
        db.commit()
    else:
        db.flush()
    result = _serialize_order(row, include_lines=True, db=db)
    if commit:
        publish_void_kds_refresh(result)
    return result



def _manual_cash_event_uuid(request_id: str | None) -> str:
    if not request_id:
        return str(uuid.uuid4())
    try:
        request_uuid = uuid.UUID(str(request_id))
        if request_uuid.version != 4 or str(request_uuid) != str(request_id).lower():
            raise ValueError
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError('Cash movement client_request_id must be a canonical UUIDv4.') from exc
    # Reuse the existing unique cash_event_uuid column to prevent duplicate
    # manual entries without changing historical records or requiring a migration.
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'hidden-oasis-pos/manual-cash/{request_uuid}'))


def _matching_manual_cash_replay(
    stored: CashMovement,
    *,
    session_id: int,
    direction: str,
    movement_type: str,
    amount: Decimal,
    category: str | None,
    note: str | None,
    reference_no: str | None,
    from_account_id: int | None,
    to_account_id: int | None,
    destination_register_id: int | None,
) -> bool:
    return (
        stored.source_order_id is None
        and stored.register_session_id == session_id
        and stored.direction == direction
        and stored.movement_type == movement_type
        and _money(stored.amount) == amount
        and (stored.category or '') == (category or '')
        and (stored.note or '') == (note or '')
        and (stored.reference_no or '') == (reference_no or '')
        and stored.accounting_financial_account_id == from_account_id
        and stored.to_accounting_financial_account_id == to_account_id
        and stored.destination_register_id == destination_register_id
    )


def create_cash_movement(
    db: Session,
    payload: CashMovementCreate,
    approved_by_user_id: int | None = None,
    source_order_id: int | None = None,
    create_outbox: bool = True,
    commit: bool = True,
):
    # Serialize all drawer writes against session close and each other.
    session = db.query(RegisterSession).options(selectinload(RegisterSession.register)).filter(
        RegisterSession.id == int(payload.register_session_id)
    ).with_for_update().first()
    if not session:
        raise ValueError('Register session not found.')
    explicit_approver = payload.approved_by_user_id or approved_by_user_id
    amount = _validated_money(payload.amount, 'Cash movement amount')
    if amount <= 0:
        raise ValueError('Cash movement amount must be greater than zero.')
    direction = str(payload.direction or '').strip().lower()
    if direction not in {'in', 'out'}:
        raise ValueError('direction must be in or out.')

    movement_type = str(payload.movement_type or '').strip().lower()
    transfer_types = {'safe_drop', 'bank_deposit', 'drawer_transfer'}
    transfer_requires_approval = movement_type in transfer_types
    requires_approval = bool(payload.requires_approval or transfer_requires_approval)
    if requires_approval and not explicit_approver:
        raise ValueError('This cash movement requires manager approval.')

    from_account_id = payload.accounting_financial_account_id or session.register.accounting_financial_account_id
    to_account_id = payload.to_accounting_financial_account_id
    destination_register = None
    if payload.destination_register_id:
        destination_register = db.query(Register).filter(Register.id == int(payload.destination_register_id)).first()
        if not destination_register:
            raise ValueError('Destination register not found.')
        if destination_register.accounting_financial_account_id:
            to_account_id = destination_register.accounting_financial_account_id
    if movement_type in transfer_types and not from_account_id:
        raise ValueError('Transfer movements require the source register to be linked to an accounting drawer/account.')
    if movement_type in transfer_types and not to_account_id:
        raise ValueError('Transfer movements require a destination account or destination register.')
    if movement_type == 'drawer_transfer' and not destination_register and not payload.destination_register_id:
        raise ValueError('Drawer transfers require a destination register.')

    cash_event_uuid = _manual_cash_event_uuid(
        payload.client_request_id if source_order_id is None else None
    )
    if source_order_id is None and payload.client_request_id:
        existing = db.query(CashMovement).filter(CashMovement.cash_event_uuid == cash_event_uuid).first()
        if existing:
            if not _matching_manual_cash_replay(
                existing,
                session_id=session.id, direction=direction, movement_type=movement_type,
                amount=amount, category=payload.category, note=payload.note,
                reference_no=payload.reference_no, from_account_id=from_account_id,
                to_account_id=to_account_id,
                destination_register_id=payload.destination_register_id,
            ):
                raise ValueError('Cash movement client_request_id was already used for a different operation.')
            existing = db.query(CashMovement).options(
                selectinload(CashMovement.register),
                selectinload(CashMovement.destination_register),
                selectinload(CashMovement.source_order),
                selectinload(CashMovement.approved_by),
            ).filter(CashMovement.id == existing.id).first()
            result = _serialize_cash_movement(existing)
            result['_was_replay'] = True
            if commit:
                db.commit()
            return result

    # Permit exact replay of an accepted movement even after a shift closes,
    # but never allow a NEW manual entry or sale to hit a closed drawer.
    if session.status != 'open' and (not source_order_id or movement_type == 'cash_sale'):
        raise ValueError('Cash movements require an open register session.')

    row = CashMovement(
        cash_event_uuid=cash_event_uuid,
        register_session_id=session.id,
        register_id=session.register_id,
        source_order_id=source_order_id,
        event_date=session.business_date,
        direction=direction,
        movement_type=movement_type,
        category=payload.category,
        amount=amount,
        note=payload.note,
        reference_no=payload.reference_no,
        approved_by_user_id=explicit_approver,
        accounting_financial_account_id=from_account_id,
        to_accounting_financial_account_id=to_account_id,
        destination_register_id=payload.destination_register_id,
        transfer_group_uuid=str(uuid.uuid4()) if movement_type in transfer_types else None,
        requires_approval=requires_approval,
    )
    db.add(row)
    db.flush()
    approval = None
    if movement_type in {'paid_out', 'adjustment_in', 'adjustment_out', 'cash_adjustment'} or requires_approval:
        approval_type = 'cash_paid_out' if movement_type == 'paid_out' else 'cash_adjustment'
        if movement_type in transfer_types:
            approval_type = 'cash_adjustment'
        approval = _record_approval(db, approval_type=approval_type, entity_type='cash_movement', entity_id=row.id, requested_by_user_id=None if source_order_id else explicit_approver, approved_by_user_id=explicit_approver, requested_reason=payload.note or payload.category or movement_type, request_details={'cash_movement_id': row.id, 'movement_type': movement_type, 'amount': row.amount, 'session_id': row.register_session_id, 'to_account_id': to_account_id, 'destination_register_id': payload.destination_register_id}, required=True, commit=False)
    _audit_event(db, action='cash_movement.created', entity_type='cash_movement', entity_id=row.id, user_id=explicit_approver or approved_by_user_id, details={'cash_movement_id': row.id, 'session_id': row.register_session_id, 'movement_type': movement_type, 'direction': direction, 'amount': row.amount, 'approval_id': approval.get('id') if approval else None, 'to_accounting_financial_account_id': to_account_id, 'destination_register_id': payload.destination_register_id}, commit=False)
    compute_session_expected_cash(db, session.id, commit=False)
    if create_outbox:
        if movement_type in transfer_types:
            create_outbox_event(
                db,
                aggregate_type='cash_movement',
                aggregate_id=row.id,
                event_type='transfer.created',
                payload={
                    'id': row.id,
                    'cash_event_uuid': row.cash_event_uuid,
                    'integration_identity_version': 2,
                    'movement_type': movement_type,
                    'transfer_date': row.event_date,
                    'from_account_id': from_account_id,
                    'to_account_id': to_account_id,
                    'amount': row.amount,
                    'reference_no': row.reference_no or row.cash_event_uuid,
                    'note': payload.note or payload.category,
                    'destination_register_id': payload.destination_register_id,
                    'transfer_group_uuid': row.transfer_group_uuid,
                    'requires_approval': requires_approval,
                },
                idempotency_key=f'transfer.created:{row.id}',
            )
        else:
            create_outbox_event(
                db,
                aggregate_type='cash_movement',
                aggregate_id=row.id,
                event_type='cash_movement.created',
                payload={
                    **_serialize_cash_movement(
                        db.query(CashMovement).options(
                            selectinload(CashMovement.register),
                            selectinload(CashMovement.destination_register),
                            selectinload(CashMovement.source_order),
                            selectinload(CashMovement.approved_by),
                        ).filter(CashMovement.id == row.id).first()
                    ),
                    'integration_identity_version': 2,
                },
                idempotency_key=f'cash_movement.created:{row.id}',
            )
    if commit:
        db.commit()
    else:
        db.flush()
    db.refresh(row)
    row = db.query(CashMovement).options(selectinload(CashMovement.register), selectinload(CashMovement.destination_register), selectinload(CashMovement.source_order), selectinload(CashMovement.approved_by)).filter(CashMovement.id == row.id).first()
    return _serialize_cash_movement(row)


def list_cash_movements(db: Session, session_id: int | None = None, limit: int = 300):
    query = db.query(CashMovement).options(
        selectinload(CashMovement.register),
        selectinload(CashMovement.destination_register),
        selectinload(CashMovement.source_order),
        selectinload(CashMovement.approved_by),
    ).order_by(CashMovement.id.desc())
    if session_id:
        query = query.filter(CashMovement.register_session_id == int(session_id))
    return [_serialize_cash_movement(row) for row in query.limit(limit).all()]


def list_kitchen_lines(db: Session, station: str | None = None, statuses: list[str] | None = None):
    statuses = statuses or ['queued', 'acknowledged', 'in_progress', 'ready']
    station = normalize_kds_station(station) if station else None
    query = db.query(PosOrderLine).options(
        selectinload(PosOrderLine.order).selectinload(PosOrder.refunds).selectinload(Refund.lines),
        selectinload(PosOrderLine.acknowledged_by),
    ).join(PosOrder, PosOrder.id == PosOrderLine.order_id).filter(
        PosOrderLine.kitchen_status.in_(statuses),
        PosOrder.status.notin_(['voided', 'cancelled']),
        PosOrder.kitchen_status.notin_(['voided', 'cancelled']),
    )
    if station and station not in {'expo', 'pass'}:
        if station in KDS_STATION_FILTER_ALIASES:
            aliases = KDS_STATION_FILTER_ALIASES[station]
            station_match = PosOrderLine.prep_station.in_([alias for alias in aliases if alias is not None])
            if None in aliases:
                station_match = or_(station_match, PosOrderLine.prep_station.is_(None))
            query = query.filter(station_match)
        else:
            query = query.filter(PosOrderLine.prep_station == station)
    if station in {'expo', 'pass'}:
        query = query.filter(PosOrderLine.kitchen_status.in_(['ready', 'in_progress', 'acknowledged']))
    query = query.order_by(PosOrderLine.id.asc())
    rows = []
    for line in query.all():
        refunded_quantity = sum(
            float(refund_line.quantity or 0)
            for refund in (line.order.refunds or [])
            for refund_line in (refund.lines or [])
            if refund_line.order_line_id == line.id
        ) if line.order else 0
        active_quantity = max(float(line.quantity or 0) - refunded_quantity, 0)
        if active_quantity <= 0.0001:
            continue
        created = utc_iso(getattr(line, 'created_at', None))
        updated = utc_iso(getattr(line, 'updated_at', None))
        priority = 'normal'
        escalation = 'normal'
        age_mins = None
        prep_mins = None
        cycle_to_ready_mins = None
        try:
            created_dt = parse_utc_iso(created)
            started_dt = parse_utc_iso(getattr(line, 'prep_started_at_text', None))
            ready_dt = parse_utc_iso(getattr(line, 'ready_at_text', None))
            current_utc = datetime.now(UTC)
            if created_dt:
                age_mins = max(0, round((current_utc - created_dt).total_seconds() / 60))
                if age_mins >= 25:
                    priority = 'critical'
                    escalation = 'critical'
                elif age_mins >= 15:
                    priority = 'rush'
                    escalation = 'rush'
                elif age_mins >= 8:
                    priority = 'watch'
                    escalation = 'watch'
            if started_dt:
                end_dt = ready_dt or current_utc
                prep_mins = max(0, round((end_dt - started_dt).total_seconds() / 60))
            if created_dt and ready_dt:
                cycle_to_ready_mins = max(0, round((ready_dt - created_dt).total_seconds() / 60))
        except Exception:
            pass
        rows.append({
            'line_id': line.id,
            'order_id': line.order_id,
            'order_no': line.order.order_no if line.order else None,
            'table_label': line.order.table_label if line.order else None,
            'guest_name': line.order.guest_name if line.order and not line.order.breakfast_reservation_id else None,
            'is_room_breakfast': bool(line.order and line.order.breakfast_reservation_id),
            'prep_station': normalize_kds_station(line.prep_station),
            'item_name_snapshot': line.item_name_snapshot,
            'quantity': active_quantity,
            'original_quantity': line.quantity,
            'refunded_quantity': refunded_quantity,
            'note': line.note,
            'kitchen_status': line.kitchen_status,
            'acknowledgement_state': line.acknowledgement_state,
            'acknowledged_at': line.acknowledged_at_text,
            'acknowledged_by_name': line.acknowledged_by.full_name if getattr(line, 'acknowledged_by', None) and line.acknowledged_by.full_name else (line.acknowledged_by.username if getattr(line, 'acknowledged_by', None) else None),
            'prep_started_at': line.prep_started_at_text,
            'ready_at': line.ready_at_text,
            'served_at': line.served_at_text,
            'item_readiness': line.item_readiness,
            'ready_quantity': min(float(line.ready_quantity or 0), active_quantity),
            'order_status': line.order.status if line.order else None,
            'created_at': created,
            'updated_at': updated,
            'age_minutes': age_mins,
            'prep_minutes': prep_mins,
            'cycle_to_ready_minutes': cycle_to_ready_mins,
            'priority': priority,
            'escalation_state': escalation,
        })
    group_sizes = {}
    for row in rows:
        group_sizes[row['order_id']] = group_sizes.get(row['order_id'], 0) + 1
    for row in rows:
        row['group_size'] = group_sizes.get(row['order_id'], 1)
    rows.sort(key=lambda r: (0 if r['priority'] == 'critical' else 1 if r['priority'] == 'rush' else 2 if r['priority'] == 'watch' else 3, r['order_no'] or '', r['line_id']))
    return rows


def update_kitchen_line_status(db: Session, line_id: int, payload, user_id: int | None = None, *,
                               allowed_stations: frozenset[str] | None = None):
    order_id = db.query(PosOrderLine.order_id).filter(PosOrderLine.id == int(line_id)).scalar()
    order = db.query(PosOrder).options(selectinload(PosOrder.lines)).filter(PosOrder.id == order_id).with_for_update().populate_existing().first() if order_id else None
    line = next((item for item in order.lines if item.id == int(line_id)), None) if order else None
    if allowed_stations is not None and (not line or normalize_kds_station(line.prep_station) not in allowed_stations):
        # Check the exact locked line, not a pre-lock station snapshot.
        raise PermissionError('Ticket item is not available at your assigned station.')
    if not line:
        raise ValueError('Kitchen line not found.')
    status = str(getattr(payload, 'kitchen_status', payload) or '').strip().lower()
    if status not in {'held', 'queued', 'acknowledged', 'in_progress', 'ready', 'served'}:
        raise ValueError('Unsupported kitchen status.')
    now = now_iso()
    previous_status = line.kitchen_status
    if order and (order.status in {'voided', 'cancelled', 'merged'} or order.kitchen_status in {'voided', 'cancelled', 'merged'}):
        raise ValueError('This order is closed. Refresh your tickets.')
    if previous_status in {'voided', 'cancelled'}:
        raise ValueError('This item is closed. Refresh your tickets.')
    if previous_status == 'served' and status != 'served':
        raise ValueError('This item was already served. Refresh your tickets.')
    if order and order.breakfast_reservation_id and getattr(payload, 'note', None) and payload.note != line.note:
        raise ValueError('Breakfast guest notes are saved with the original ticket.')
    line.kitchen_status = status
    if getattr(payload, 'note', None):
        line.note = payload.note
    if getattr(payload, 'acknowledgement_state', None):
        line.acknowledgement_state = payload.acknowledgement_state
    if status in {'acknowledged', 'in_progress', 'ready', 'served'} and line.acknowledgement_state == 'unacknowledged':
        line.acknowledgement_state = 'acknowledged'
    if line.acknowledgement_state == 'acknowledged' and not line.acknowledged_at_text:
        line.acknowledged_at_text = now
        line.acknowledged_by_user_id = user_id
    if status == 'in_progress' and not line.prep_started_at_text:
        line.prep_started_at_text = now
    ready_quantity = getattr(payload, 'ready_quantity', None)
    if ready_quantity is not None:
        line.ready_quantity = max(0, min(float(ready_quantity or 0), float(line.quantity or 0)))
        line.item_readiness = getattr(payload, 'item_readiness', None) or ('partial' if line.ready_quantity < float(line.quantity or 0) else 'ready')
    if getattr(payload, 'item_readiness', None) and ready_quantity is None:
        line.item_readiness = payload.item_readiness
    if status == 'in_progress' and previous_status == 'ready':
        # Recalled food is no longer ready for handoff. Preserve the original
        # start time, but require a fresh readiness count and timestamp.
        line.ready_at_text = None
        line.ready_quantity = 0
        line.item_readiness = 'not_ready'
    if status == 'ready':
        if previous_status != 'ready' or not line.ready_at_text:
            line.ready_at_text = now
        line.ready_quantity = float(line.quantity or 0)
        line.item_readiness = 'ready'
        if not line.prep_started_at_text:
            line.prep_started_at_text = now
    elif status == 'served':
        if previous_status != 'served' or not line.served_at_text:
            line.served_at_text = now
        line.item_readiness = 'ready'
        line.ready_quantity = float(line.quantity or 0)
    elif status in {'queued', 'held'}:
        line.item_readiness = 'not_ready'
        line.ready_quantity = 0
    db.add(line)
    order = line.order
    if order:
        statuses = {row.kitchen_status for row in order.lines}
        if statuses == {'served'}:
            order.kitchen_status = 'served'
        elif statuses and statuses <= {'ready', 'served'}:
            order.kitchen_status = 'ready'
        elif statuses == {'held'}:
            order.kitchen_status = 'held'
        elif 'in_progress' in statuses:
            order.kitchen_status = 'in_progress'
        elif 'acknowledged' in statuses:
            order.kitchen_status = 'acknowledged'
        else:
            order.kitchen_status = 'queued'
        db.add(order)
    # Line and order must either both persist or both roll back. Publish only
    # after that single transaction is durably committed.
    db.commit()
    if order:
        _publish_kds_refresh(_order_stations(order), reason='ticket_line_updated', payload={'order_id': order.id, 'order_no': order.order_no, 'line_id': line.id, 'kitchen_status': line.kitchen_status})
    return {'ok': True, 'line_id': line.id, 'kitchen_status': line.kitchen_status, 'acknowledgement_state': line.acknowledgement_state, 'item_readiness': line.item_readiness, 'ready_quantity': line.ready_quantity}


def list_outbox_events(db: Session, status: str | None = None, limit: int = 200):
    """Return the newest N rows matching the *effective* operator status.

    Stored outbox statuses can be suppressed for POS-local catalog events and
    disabled Inventory integrations. Filtering after LIMIT silently concealed
    older matching rows. Stream the read-only query in batches instead and
    apply the limit after effective-status evaluation.
    """
    query = db.query(SyncOutboxEvent).order_by(SyncOutboxEvent.id.desc())
    if status == 'suppressed':
        query = query.filter(SyncOutboxEvent.status.in_([
            'pending', 'failed', 'error', 'blocked',
            'inventory_pending', 'inventory_retry', 'suppressed',
        ]))
    elif status:
        query = query.filter(SyncOutboxEvent.status == status)
    rows = []
    for event in query.yield_per(100):
        row = _serialize_outbox(event)
        if status and row['status'] != status:
            continue
        rows.append(row)
        if len(rows) >= limit:
            break
    return rows


def dashboard_summary(db: Session):
    """Preserve the API contract while isolating read-only aggregate queries."""
    return build_dashboard_summary(
        db,
        today=today_iso(),
        inventory_integration_enabled=settings.inventory_integration_enabled,
        suppression_reason=outbox_suppression_reason,
        serialize_session=_serialize_session,
    )
