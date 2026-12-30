from fastapi import APIRouter, Depends

from app.api.after_hours import router as after_hours_router
from app.api.approvals import router as approvals_router
from app.api.audit import router as audit_router
from app.api.auth import router as auth_router
from app.api.breakfast import router as breakfast_router
from app.api.cash import router as cash_router
from app.api.chiller_source import router as chiller_source_router
from app.api.catalog import router as catalog_router
from app.api.customer_display import router as customer_display_router
from app.api.dashboard import router as dashboard_router
from app.api.kitchen import router as kitchen_router
from app.api.my_work import router as my_work_router
from app.api.my_work import same_operator
from app.api.orders import router as orders_router
from app.api.reception_breakfast import router as reception_breakfast_router
from app.api.reception_summary import router as reception_summary_router
from app.api.recipes import router as recipes_router
from app.api.registers import router as registers_router
from app.api.reports import router as reports_router
from app.api.room_charges import router as room_charges_router
from app.api.seed import router as seed_router
from app.api.sessions import router as sessions_router
from app.api.staff_integrations import router as staff_integrations_router
from app.api.sync import router as sync_router
from app.api.system_settings import router as system_settings_router
from app.services.browser_auth import validate_browser_csrf

api_router = APIRouter(dependencies=[Depends(validate_browser_csrf)])
api_router.include_router(my_work_router, tags=['my-work'])
api_router.include_router(reception_breakfast_router, dependencies=[Depends(same_operator)], prefix='/reception-breakfast', tags=['reception-breakfast'])
api_router.include_router(after_hours_router, dependencies=[Depends(same_operator)], prefix='/after-hours', tags=['after-hours'])
api_router.include_router(auth_router, prefix='/auth', tags=['auth'])
api_router.include_router(dashboard_router, prefix='/dashboard', tags=['dashboard'])
api_router.include_router(customer_display_router, prefix='/customer-display', tags=['customer-display'])
api_router.include_router(catalog_router, prefix='/catalog', tags=['catalog'])
api_router.include_router(registers_router, prefix='/registers', tags=['registers'])
api_router.include_router(sessions_router, prefix='/register-sessions', tags=['register-sessions'])
api_router.include_router(orders_router, prefix='/orders', tags=['orders'])
api_router.include_router(recipes_router, prefix='/recipes', tags=['recipes'])
api_router.include_router(reports_router, prefix='/reports', tags=['reports'])
api_router.include_router(room_charges_router, prefix='/room-charges', tags=['room-charges'])
api_router.include_router(cash_router, prefix='/cash-movements', tags=['cash-movements'])
api_router.include_router(kitchen_router, prefix='/kitchen', tags=['kitchen'])
api_router.include_router(reception_summary_router, prefix='/kitchen', tags=['reception-summary'])
api_router.include_router(chiller_source_router, prefix='/integrations/accounting', tags=['private-chiller-source'])
api_router.include_router(staff_integrations_router, prefix='/integrations/staff', tags=['staff-integration'])
api_router.include_router(sync_router, prefix='/sync', tags=['sync'])
api_router.include_router(system_settings_router, prefix='/system-settings', tags=['system-settings'])
api_router.include_router(seed_router, prefix='/seed', tags=['seed'])
api_router.include_router(audit_router, prefix='/audit', tags=['audit'])
api_router.include_router(approvals_router, prefix='/approvals', tags=['approvals'])

api_router.include_router(breakfast_router,prefix='/breakfast',tags=['breakfast'])
