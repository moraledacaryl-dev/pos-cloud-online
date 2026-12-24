from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import require_permissions
from app.db.database import get_db
from app.services.breakfast_orders import (
    BreakfastCreate,
    BreakfastQuoteChanged,
    BreakfastUnavailable,
    call,
    create_breakfast_order,
    list_choices,
)
from app.services.pos_service import today_iso

router=APIRouter()
@router.get('/choices')
def choices(db:Session=Depends(get_db),user=Depends(require_permissions('orders.manage'))):
    try:
        return {'allowances':call('allowances/'+today_iso()),'catalog':list_choices(db),'service_date':today_iso()}
    except BreakfastUnavailable as e:raise HTTPException(503,str(e))
    except ValueError as e:raise HTTPException(400,str(e))

@router.post('/orders')
def order(payload:BreakfastCreate,db:Session=Depends(get_db),user=Depends(require_permissions('orders.manage'))):
    try:return create_breakfast_order(db,payload,user.id)
    except BreakfastQuoteChanged as e:db.rollback();raise HTTPException(409,{'code':'breakfast_quote_changed','message':str(e)})
    except BreakfastUnavailable as e:db.rollback();raise HTTPException(503,str(e))
    except ValueError as e:db.rollback();raise HTTPException(400,str(e))
