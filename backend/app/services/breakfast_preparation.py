"""Non-financial planned and actual beverage preparation."""
import os
from datetime import date, timedelta
from decimal import Decimal

from app.models.entities import BreakfastDrinkTask, CatalogItem, PosOrder, PosOrderLine
from app.services.kds_station_scope import restricted_scope
from app.services.order_pricing_domain import is_breakfast_catalog_item
from app.services.permission_service import get_user_permission_keys, has_kitchen_breakfast_cafe_access, operational_role_access
from app.services.pos_service import today_iso

DRINKS={'brewed_coffee':'Brewed coffee','sikwate':'Sikwate'}

def enabled():
    return os.getenv('POS_BREAKFAST_PRESELECTION_ENABLED','').lower()=='true'

def configured_station():
    value=os.getenv('POS_BREAKFAST_DRINK_STATION','').strip().lower()
    if value not in {'cafe','bar'}:
        raise ValueError('Breakfast drink station is not configured.')
    return value

def station():
    if not enabled():
        raise ValueError('Breakfast drink station is not configured.')
    return configured_station()


def eligible_meals(db):
    rows = db.query(CatalogItem).filter(CatalogItem.is_active == True, CatalogItem.is_available == True).order_by(CatalogItem.display_name)
    return [r for r in rows if r.availability_override is not False and is_breakfast_catalog_item(r)
            and not Decimal(str(r.tax_rate or 0)) and not Decimal(str(r.service_charge_rate or 0))]


def catalog(db):
    station()
    return {'meals': [{'catalog_item_id': r.id, 'name': r.display_name} for r in eligible_meals(db)], 'drinks': DRINKS}


def roles(db, user):
    # Primary operational roles have owner-controlled workspace permissions.
    role=str(user.role or '').lower()
    dual_cafe = role == 'kitchen' and station() == 'cafe' and has_kitchen_breakfast_cafe_access(db, user)
    if role == 'kitchen_barista':
        allowed = user.is_active and 'kitchen.view' in get_user_permission_keys(db, user)
        food=bool(allowed and operational_role_access(db, 'kitchen')['tickets'])
        drink=bool(allowed and station() == 'cafe' and operational_role_access(db, 'barista')['tickets'])
    else:
        supervisor=role in {'owner','admin','manager'}
        beverage=role=='barista' or (role=='cafe' and station()=='cafe') or (role=='bar' and station()=='bar')
        food,drink=supervisor or role=='kitchen', supervisor or beverage or dual_cafe
    scope=restricted_scope(db,user)
    if scope is not None:
        food=food and 'kitchen' in scope
        # Preserve the explicitly assigned, existing breakfast-only drink role;
        # it does not grant ordinary Cafe KDS tickets or terminal access.
        drink=drink and (station() in scope or (dual_cafe and 'kitchen' in scope))
    return food,drink

def queue(db,row,authorization,user_id):
    choices=authorization['choices']
    if not any(c.get('drink_choice') for c in choices):return
    target=station()
    db.flush()
    lines=db.query(PosOrderLine).filter_by(order_id=row.id).order_by(PosOrderLine.id).all()
    if len(lines)<len(choices):raise ValueError('Breakfast food ticket missing.')
    for line,choice in zip(lines,choices):
        drink=choice.get('drink_choice')
        if drink not in DRINKS or line.catalog_item_id!=choice['catalog_item_id']:raise ValueError('Breakfast drink authorization changed.')
        db.add(BreakfastDrinkTask(order_id=row.id,meal_line_id=line.id,guest_slot=choice['guest_slot'],drink_choice=drink,station=target,status='queued',updated_by=user_id))
    db.flush()

def void_tasks(db,row,user_id):
    tasks=db.query(BreakfastDrinkTask).filter_by(order_id=row.id).with_for_update().all()
    if any(t.status in {'in_progress','ready','served'} for t in tasks):
        raise ValueError('Breakfast drinks have started. Ask a manager to correct the order.')
    for t in tasks:
        t.status='cancelled';t.updated_by=user_id

def plan(db,day,user,gateway):
    target=station()
    today=date.fromisoformat(today_iso())
    if day not in (today,today+timedelta(days=1)):raise ValueError('Choose today or tomorrow.')
    food,drink=roles(db, user)
    if not(food or drink):raise PermissionError
    rows=gateway('plans/'+day.isoformat())
    return {'service_date':day.isoformat(),'drink_station':target,'food':food,'drink':drink,'plans':[{'id':r['id'],'guest_slot':r['guest_slot'],**({'meal_name':r['meal_name'],'note':r['note']} if food else {}),**({'drink_choice':r['drink_choice'],'drink_name':DRINKS[r['drink_choice']]} if drink else {})} for r in rows]}

def tasks(db,user):
    target=station()
    if not roles(db, user)[1]:return []
    rows=db.query(BreakfastDrinkTask,PosOrder).join(PosOrder,BreakfastDrinkTask.order_id==PosOrder.id).filter(BreakfastDrinkTask.station==target,PosOrder.business_date==today_iso(),PosOrder.status.notin_(['voided','cancelled','refunded']),BreakfastDrinkTask.status!='cancelled').all()
    return [{'id':t.id,'order_no':o.order_no,'guest_slot':t.guest_slot,'drink_name':DRINKS[t.drink_choice],'status':t.status,'station':t.station} for t,o in rows]

def transition(db,task_id,next_status,user):
    target=station()
    if not roles(db, user)[1]:raise PermissionError
    # Lock the order before the task; same order as void.
    ref=db.get(BreakfastDrinkTask,task_id)
    if not ref:raise ValueError('Drink task not found.')
    order=db.query(PosOrder).filter_by(id=ref.order_id).with_for_update().populate_existing().first()
    task=db.query(BreakfastDrinkTask).filter_by(id=task_id).with_for_update().populate_existing().first()
    if task.station!=target or order.business_date!=today_iso() or order.status in {'voided','cancelled','refunded'}:raise ValueError('Drink ticket is not active.')
    if task.status==next_status:return {'status':task.status}
    if {'queued':'in_progress','in_progress':'ready','ready':'served'}.get(task.status)!=next_status:raise ValueError('Drink status changed. Refresh the ticket.')
    task.status=next_status;task.updated_by=user.id
    db.commit()
    return {'status':task.status}
