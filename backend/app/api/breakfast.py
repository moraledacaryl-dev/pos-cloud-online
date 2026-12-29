import hmac
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import require_permissions, require_scoped_kds_operator
from app.db.database import get_db
from app.services import breakfast_preparation as prep
from app.services.breakfast_orders import (
    BreakfastCreate,
    BreakfastPlanChanged,
    BreakfastQuoteChanged,
    BreakfastUnavailable,
    call,
    config,
    create_breakfast_order,
    list_choices,
)
from app.services.pos_service import today_iso

router=APIRouter()
@router.get('/choices')
def choices(db:Session=Depends(get_db),user=Depends(require_permissions('orders.manage'))):
    try:
        return {'allowances':call('allowances/'+today_iso()),'catalog':list_choices(db),'service_date':today_iso(),'planning_enabled':prep.enabled()}
    except BreakfastUnavailable as e:raise HTTPException(503,str(e))
    except ValueError as e:raise HTTPException(400,str(e))

@router.post('/orders')
def order(payload:BreakfastCreate,db:Session=Depends(get_db),user=Depends(require_permissions('orders.manage'))):
    try:return create_breakfast_order(db,payload,user.id)
    except BreakfastQuoteChanged as e:db.rollback();raise HTTPException(409,{'code':'breakfast_quote_changed','message':str(e)})
    except BreakfastPlanChanged as e:db.rollback();raise HTTPException(409,{'code':'breakfast_plan_changed','message':str(e)})
    except BreakfastUnavailable as e:db.rollback();raise HTTPException(503,str(e))
    except ValueError as e:db.rollback();raise HTTPException(400,str(e))

@router.get('/service/planning-catalog')
def planning_catalog(db:Session=Depends(get_db),key:str|None=Header(default=None,alias='X-Breakfast-Service-Key')):
    try:_,expected=config()
    except BreakfastUnavailable as e:raise HTTPException(503,str(e))
    if not key or not hmac.compare_digest(key,expected):raise HTTPException(401,'Invalid breakfast service credential.')
    try:return prep.catalog(db)
    except ValueError as e:raise HTTPException(503,str(e))

@router.get('/preparation-plan', dependencies=[Depends(require_scoped_kds_operator)])
def preparation_plan(service_date:date,db:Session=Depends(get_db),user=Depends(require_permissions('kitchen.view'))):
    if not prep.enabled():return {'enabled':False}
    try:return {'enabled':True,**prep.plan(db,service_date,user,call)}
    except PermissionError:raise HTTPException(403,'Breakfast preparation role required.')
    except (ValueError,BreakfastUnavailable) as e:raise HTTPException(503,str(e))

@router.get('/drink-tasks', dependencies=[Depends(require_scoped_kds_operator)])
def drink_tasks(db:Session=Depends(get_db),user=Depends(require_permissions('kitchen.view'))):
    if not prep.enabled():return []
    try:return prep.tasks(db,user)
    except ValueError as e:raise HTTPException(503,str(e))

class DrinkUpdate(BaseModel):
    status:Literal['in_progress','ready','served']

@router.post('/drink-tasks/{task_id}/status', dependencies=[Depends(require_scoped_kds_operator)])
def drink_status(task_id:int,payload:DrinkUpdate,db:Session=Depends(get_db),user=Depends(require_permissions('kitchen.view'))):
    try:return prep.transition(db,task_id,payload.status,user)
    except PermissionError:raise HTTPException(403,'Breakfast drink station required.')
    except ValueError as e:db.rollback();raise HTTPException(409,str(e))
