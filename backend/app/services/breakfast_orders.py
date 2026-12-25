"""Scoped, default-disabled POS bridge. Accounting owns entitlement; POS owns catalog, tender and KDS."""
import json
import os
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy import or_

from app.models.entities import CatalogItem, PosOrder, RegisterSession, SyncOutboxEvent
from app.schemas.common import OrderCreate, OrderLineCreate
from app.services.order_pricing_domain import is_breakfast_catalog_item, validated_modifier_total
from app.services.pos_service import create_order, get_order, today_iso

SOURCE='canonical_breakfast'
EVENT='breakfast.redemption.link'
class BreakfastUnavailable(ValueError): pass
class BreakfastQuoteChanged(ValueError): pass
class BreakfastPlanChanged(ValueError): pass
PLAN_CHANGED='Breakfast plan changed. Refresh before sending. No reservation was created.'
QUOTE_CHANGED='Breakfast price changed. Refresh and review before sending. No reservation was created.'
class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid')
class Choice(Strict):
    guest_slot:StrictInt=Field(ge=1,le=100)
    charge_kind:Literal['included','additional']
    catalog_item_id:StrictInt=Field(gt=0)
    note:str=Field(default='',max_length=500)
    modifiers:list[dict]=Field(default_factory=list,max_length=30)
    drink_choice:Literal['brewed_coffee','sikwate']|None=None
    plan_revision:StrictInt|None=Field(default=None,ge=1)
class Extra(Strict):
    catalog_item_id:StrictInt=Field(gt=0)
    quantity:StrictInt=Field(ge=1,le=100)
    note:str=Field(default='',max_length=500)
    modifiers:list[dict]=Field(default_factory=list,max_length=30)
class BreakfastCreate(Strict):
    client_request_id:str
    register_session_id:StrictInt=Field(gt=0)
    booking_id:StrictInt=Field(gt=0)
    service_date:date
    expected_additional_price:Decimal|None=Field(default=None,ge=0,le=1000000,decimal_places=2)
    @field_validator('expected_additional_price')
    @classmethod
    def normalize_price(cls,value):
        return value.quantize(Decimal('0.01')) if value is not None else None
    choices:list[Choice]=Field(min_length=1,max_length=100)
    extras:list[Extra]=Field(default_factory=list,max_length=100)
    @field_validator('client_request_id')
    @classmethod
    def request_id(cls,v):
        try:key=uuid.UUID(v)
        except (ValueError,TypeError):raise ValueError('Stable UUID4 required.')
        if key.version!=4 or str(key)!=v.lower():raise ValueError('Stable UUID4 required.')
        return str(key)

def config():
    key=os.getenv('ACCOUNTING_POS_BREAKFAST_KEY','').strip()
    url=os.getenv('ACCOUNTING_POS_BREAKFAST_URL','').strip().rstrip('/')
    try:u=urlsplit(url);port=u.port
    except ValueError:
        raise BreakfastUnavailable('Breakfast connection is not configured.') from None
    from app.core.settings import looks_like_placeholder_secret, settings
    existing={settings.secret_key,settings.accounting_integration_secret,settings.integration_api_key,settings.inventory_integration_token,settings.operations_integration_key,settings.staff_integration_key}
    if len(key)<32 or looks_like_placeholder_secret(key) or key in existing or u.scheme!='http' or u.hostname not in {'127.0.0.1','localhost','::1'} or not port or u.username or u.password or u.path or u.query or u.fragment:
        raise BreakfastUnavailable('Breakfast connection is not configured.')
    return url,key

def call(path,body=None):
    base,key=config()
    try:
        with httpx.Client(timeout=8,trust_env=False,follow_redirects=False) as client:
            response=client.request('GET' if body is None else 'POST',base+'/api/breakfast/service/'+path,json=body,headers={'X-Breakfast-Service-Key':key})
        if response.status_code in {400,409}:
            detail=response.json().get('detail','Breakfast request rejected.')
            if response.status_code==409 and isinstance(detail,dict) and detail.get('code')=='breakfast_quote_changed':
                raise BreakfastQuoteChanged(QUOTE_CHANGED)
            if response.status_code==409 and isinstance(detail,dict) and detail.get('code')=='breakfast_plan_changed':
                raise BreakfastPlanChanged(PLAN_CHANGED)
            raise ValueError(detail)
        if response.status_code!=200:raise BreakfastUnavailable('Breakfast connection unavailable. Check the same request; do not start another ticket.')
        return response.json()
    except httpx.HTTPError as exc:raise BreakfastUnavailable('Breakfast connection unavailable. Retry the same saved request.') from exc

def _catalog(db,choices,extras):
    ids={x.catalog_item_id for x in [*choices,*extras]}
    rows={r.id:r for r in db.query(CatalogItem).filter(CatalogItem.id.in_(ids)).order_by(CatalogItem.id).with_for_update().populate_existing().all()}
    for c in [*choices,*extras]:
        r=rows.get(c.catalog_item_id)
        if not r or not r.is_active or not r.is_available or r.availability_override is False:raise ValueError('A selected breakfast item is unavailable.')
        delta=validated_modifier_total(r.display_name,r.modifier_groups_json,c.modifiers)
        if delta<0:raise ValueError('Breakfast upgrades must use nonnegative catalog prices.')
        is_breakfast=is_breakfast_catalog_item(r)
        if isinstance(c,Extra) and is_breakfast:raise ValueError('A breakfast meal must use a guest slot, not an add-on.')
        if isinstance(c,Choice) and not is_breakfast:
            raise ValueError('Choose a verified Breakfast menu item for each guest slot.')
        if isinstance(c,Choice) and (Decimal(str(r.tax_rate or 0)) or Decimal(str(r.service_charge_rate or 0))):
            raise ValueError('Breakfast fixed-price tax/service setup requires owner review.')
    return rows

def list_choices(db):
    rows=db.query(CatalogItem).filter(CatalogItem.is_active==True,CatalogItem.is_available==True).order_by(CatalogItem.display_name).all()
    return [{'catalog_item_id':r.id,'name':r.display_name,'category':r.category_name,'price':str(r.price),
             'breakfast':is_breakfast_catalog_item(r),
             'modifiers':json.loads(r.modifier_groups_json or '[]')} for r in rows if r.availability_override is not False]

def choice_data(value):
    data=value.model_dump(mode='json')
    for key in ('drink_choice','plan_revision'):
        if data.get(key) is None:data.pop(key,None)
    return data

def _assignment(payload,actor_id):
    return {'client_request_id':payload.client_request_id,'booking_id':payload.booking_id,
            'service_date':payload.service_date.isoformat(),'actor_id':actor_id,
            'expected_additional_price':format(payload.expected_additional_price,'f') if payload.expected_additional_price is not None else None,
            'choices':[choice_data(x) for x in payload.choices],'extras':[x.model_dump(mode='json') for x in payload.extras]}

def create_breakfast_order(db,payload,actor_id,*,gateway=call):
    service_date=payload.service_date.isoformat()
    assign=_assignment(payload,actor_id)
    # Order replay checks its original immutable payload independently of menu changes.
    expected_uuid=str(uuid.uuid5(uuid.NAMESPACE_URL,f'hidden-oasis-pos/order-create/{payload.client_request_id}'))
    existing=db.query(PosOrder).filter_by(order_uuid=expected_uuid).first()
    if existing and (existing.breakfast_reservation_id!=payload.client_request_id or existing.cashier_user_id!=actor_id):
        raise ValueError('This request ID belongs to another order.')
    if not existing:
        s=db.query(RegisterSession).filter_by(id=payload.register_session_id).with_for_update().first()
        if not s or s.status!='open' or s.business_date!=service_date or service_date!=today_iso():
            raise ValueError('Choose an open register for today’s confirmed breakfast date.')
        if len({x.guest_slot for x in payload.choices})!=len(payload.choices):raise ValueError('Each guest must have one distinct slot.')
        _catalog(db,payload.choices,payload.extras)
        from app.services import breakfast_preparation as prep
        if prep.enabled():
            prep.station()
            if any(not c.drink_choice for c in payload.choices):raise ValueError('Choose one included drink for every guest.')
        elif any(c.drink_choice or c.plan_revision for c in payload.choices):raise ValueError('Breakfast planning is not active.')
    authorization=gateway('reserve',assign)
    # Verify the immutable Accounting snapshot (the client carries only its displayed expected quote).
    try:
        snapshot=Decimal(str(authorization['additional_price_snapshot']))
        if not snapshot.is_finite() or not 0<=snapshot<=Decimal('1000000') or snapshot!=snapshot.quantize(Decimal('0.01')):raise ValueError
        if any(x['charge_kind']=='additional' for x in assign['choices']) and snapshot!=payload.expected_additional_price:raise ValueError
        expected_choices=[{**x,'base_price':format((Decimal('0') if x['charge_kind']=='included' else snapshot).quantize(Decimal('0.01')),'f')} for x in assign['choices']]
        base_total=sum((Decimal(x['base_price']) for x in expected_choices),Decimal('0'))
        if (authorization.get('reservation_id')!=payload.client_request_id or authorization.get('booking_id')!=payload.booking_id
            or authorization.get('service_date')!=service_date or authorization.get('choices')!=expected_choices
            or authorization.get('extras')!=assign['extras'] or Decimal(str(authorization.get('base_total')))!=base_total
            or not authorization.get('booking_key')):raise ValueError
    except (ValueError,KeyError,ArithmeticError,TypeError):
        raise BreakfastUnavailable('Breakfast authorization could not be verified.') from None
    if not existing and authorization.get('state')!='reserved':
        raise BreakfastUnavailable('Reservation already has a linked POS ticket. Reconcile the original order rather than creating another.')
    if existing:
        if existing.register_session_id!=payload.register_session_id:raise ValueError('Original order uses a different register session.')
        return get_order(db,existing.id)
    def notes(value):
        options=[str(label) for g in value.modifiers for label in g.get('labels',[])]
        return (' · Upgrades: '+', '.join(options) if options else '')+(' · '+value.note if value.note else '')
    lines=[]
    for c in payload.choices:
        lines.append(OrderLineCreate(catalog_item_id=c.catalog_item_id,quantity=1,modifiers=c.modifiers,
            note=f"Guest {c.guest_slot}"+notes(c)))
    for x in payload.extras:
        lines.append(OrderLineCreate(catalog_item_id=x.catalog_item_id,quantity=x.quantity,modifiers=x.modifiers,note='Breakfast add-on'+notes(x)))
    order=OrderCreate(register_session_id=payload.register_session_id,client_request_id=payload.client_request_id,
        order_type='dine_in',source_channel=SOURCE,service_area='Breakfast',table_label=authorization.get('room_name') or f'Booking {payload.booking_id}',seat_count=len(payload.choices),
        note=f'Room breakfast · booking {payload.booking_id} · {service_date}',lines=lines)
    return create_order(db,order,user_id=actor_id,breakfast_authorization=authorization)

def enqueue_link(db,row):
    payload={'reservation_id':row.breakfast_reservation_id,'pos_order_uuid':row.order_uuid,'pos_order_no':row.order_no}
    key='breakfast-link:'+row.breakfast_reservation_id
    if not db.query(SyncOutboxEvent).filter_by(idempotency_key=key).first():
        db.add(SyncOutboxEvent(event_uuid=str(uuid.uuid4()),aggregate_type='order',aggregate_id=row.id,
                 event_type=EVENT,idempotency_key=key,payload_json=json.dumps(payload,separators=(',',':')),status='breakfast_pending'))
    db.flush()

def run_link_outbox(db,limit=25,*,event_id=None,gateway=call):
    now=datetime.now(UTC).replace(tzinfo=None,microsecond=0).isoformat()
    q=db.query(SyncOutboxEvent).filter(SyncOutboxEvent.event_type==EVENT,SyncOutboxEvent.status.in_(['breakfast_pending','breakfast_retry']),
             or_(SyncOutboxEvent.next_retry_at.is_(None),SyncOutboxEvent.next_retry_at<=now))
    if event_id:q=q.filter(SyncOutboxEvent.id==event_id)
    synced=failed=0
    for event in q.order_by(SyncOutboxEvent.id).limit(limit).all():
        try:
            data=json.loads(event.payload_json)
            p=gateway('link/'+data['reservation_id'],{'pos_order_uuid':data['pos_order_uuid'],'pos_order_no':data['pos_order_no']})
            if p.get('pos_order_uuid')!=data['pos_order_uuid'] or p.get('state')!='linked':raise ValueError('Link acknowledgement did not match.')
            event.status='synced';event.synced_at=now;event.last_error=None;event.next_retry_at=None;synced+=1
        except Exception:
            event.status='breakfast_retry';event.retry_count+=1;event.last_error='Breakfast linkage pending; verify original reservation before retry.'
            event.next_retry_at=(datetime.now(UTC).replace(tzinfo=None,microsecond=0)+timedelta(minutes=min(event.retry_count*2,30))).isoformat();failed+=1
        db.commit()
    return {'ok':failed==0,'synced':synced,'failed':failed}
