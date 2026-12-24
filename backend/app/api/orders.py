from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import require_permissions
from app.db.database import get_db
from app.models.entities import PosOrder
from app.schemas.common import (
    OrderCreate,
    OrderPayPayload,
    OrderTableMergePayload,
    OrderTableTransferPayload,
    OrderUpdate,
    OrderVoidPayload,
    RefundCreate,
)
from app.services.approval_guard import consume_protected_approval, reject_legacy_client_approver
from app.services.inventory_integration import (
    enqueue_inventory_event,
    should_reverse_inventory_for_refund,
    should_reverse_inventory_for_void,
)
from app.services.operations_integration import enqueue_operations_event
from app.services.order_state_policy import assert_order_action, policy_snapshot
from app.services.payment_control_policy import validate_payment_control
from app.services.permission_service import get_user_permission_keys
from app.services.pos_service import (
    OrderCreateReplayConflict,
    create_order,
    create_refund,
    find_order_creation_replay,
    get_order,
    list_orders,
    list_refunds,
    lock_order_creation_session,
    merge_order_table,
    pay_order,
    publish_order_kds_refresh,
    publish_refund_kds_refresh,
    publish_void_kds_refresh,
    set_order_status,
    transfer_order_table,
    update_order,
    void_order,
)
from app.services.room_charge_policy import validate_checkout_folio_identity

router = APIRouter()


def _assert_order_action(db: Session, order_id: int, action: str) -> PosOrder:
    row = db.get(PosOrder, int(order_id))
    if not row:
        raise ValueError('Order not found.')
    assert_order_action(row.status, action)
    return row


def _has_discount(payload) -> bool:
    return any(float(getattr(line, 'discount_amount', 0) or 0) > 0.009 for line in (getattr(payload, 'lines', None) or []))


@router.get('/state-policy')
def state_policy(user=Depends(require_permissions('pos.use'))):
    return policy_snapshot()


@router.get('')
def orders(status: str | None = None, session_id: int | None = None, q: str | None = None, business_date: str | None = None, limit: int = Query(default=200, ge=1, le=500), db: Session = Depends(get_db), user=Depends(require_permissions('pos.use'))):
    return list_orders(db, status=status, session_id=session_id, q=q, business_date=business_date, limit=limit)


@router.get('/{order_id}')
def order_detail(order_id: int, db: Session = Depends(get_db), user=Depends(require_permissions('pos.use'))):
    try:
        return get_order(db, order_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post('')
def add_order(payload: OrderCreate, db: Session = Depends(get_db), current_user=Depends(require_permissions('orders.manage'))):
    try:
        reject_legacy_client_approver(payload)
        if payload.client_request_id is not None:
            lock_order_creation_session(db,payload)
            replay = find_order_creation_replay(db,payload,getattr(current_user,'id',None))
            if replay is not None:
                return replay
        if _has_discount(payload):
            with consume_protected_approval(
                db,
                requester=current_user,
                payload=payload,
                approval_type='discount',
                entity_type='order',
                entity_id=None,
                requested_reason='Discounted order creation',
            ):
                return create_order(db, payload, user_id=getattr(current_user, 'id', None))
        return create_order(db, payload, user_id=getattr(current_user, 'id', None))
    except OrderCreateReplayConflict as e:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))


@router.put('/{order_id}')
def edit_order(order_id: int, payload: OrderUpdate, db: Session = Depends(get_db), user=Depends(require_permissions('orders.manage'))):
    try:
        reject_legacy_client_approver(payload)
        _assert_order_action(db, order_id, 'edit')
        if _has_discount(payload):
            with consume_protected_approval(
                db,
                requester=user,
                payload=payload,
                approval_type='discount',
                entity_type='order',
                entity_id=order_id,
                requested_reason='Discounted order update',
            ):
                return update_order(db, order_id, payload, user_id=getattr(user, 'id', None))
        return update_order(db, order_id, payload, user_id=getattr(user, 'id', None))
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))


@router.post('/{order_id}/hold')
def hold_order(order_id: int, db: Session = Depends(get_db), user=Depends(require_permissions('orders.manage'))):
    try:
        _assert_order_action(db, order_id, 'hold')
        return set_order_status(db, order_id, 'held', user_id=getattr(user, 'id', None))
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))


@router.post('/{order_id}/resume')
def resume_order(order_id: int, db: Session = Depends(get_db), user=Depends(require_permissions('orders.manage'))):
    try:
        _assert_order_action(db, order_id, 'resume')
        return set_order_status(db, order_id, 'draft', user_id=getattr(user, 'id', None))
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))


@router.post('/{order_id}/pay')
def settle_order(order_id: int, payload: OrderPayPayload, db: Session = Depends(get_db), current_user=Depends(require_permissions('orders.manage'))):
    try:
        _assert_order_action(db, order_id, 'pay')
        order_snapshot = get_order(db, order_id)
        validate_payment_control(order_snapshot, payload.payments)
        # Permission discovery must not commit the financial transaction before settlement.
        validate_checkout_folio_identity(db, order_snapshot, payload.payments, get_user_permission_keys(db, current_user, commit=False))
        result = pay_order(db, order_id, payload, user_id=getattr(current_user, 'id', None), commit=False)
        enqueue_inventory_event(db, result, 'sale_completed', commit=False)
        enqueue_operations_event(
            db,
            'order.finalized',
            f'order-finalized:{order_id}',
            title=f'POS order finalized #{order_id}',
            summary='A POS order was finalized.',
            payload={'order': result},
            subject_type='order',
            subject_id=order_id,
            external_user_id=getattr(current_user, 'id', None),
            commit=False,
        )
        db.commit()
        # The kitchen signal must not precede a successful financial commit.
        publish_order_kds_refresh(result)
        return result
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        db.rollback()
        raise


@router.post('/{order_id}/transfer-table')
def transfer_table(order_id: int, payload: OrderTableTransferPayload, db: Session = Depends(get_db), user=Depends(require_permissions('orders.manage'))):
    try:
        _assert_order_action(db, order_id, 'transfer_table')
        return transfer_order_table(db, order_id, payload.target_table_label, target_service_area=payload.target_service_area, user_id=getattr(user, 'id', None))
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))


@router.post('/{order_id}/merge-table')
def merge_table(order_id: int, payload: OrderTableMergePayload, db: Session = Depends(get_db), user=Depends(require_permissions('orders.manage'))):
    try:
        _assert_order_action(db, order_id, 'merge_table')
        return merge_order_table(db, order_id, payload.target_table_label, target_service_area=payload.target_service_area, user_id=getattr(user, 'id', None))
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))


@router.post('/{order_id}/void')
def cancel_order(order_id: int, payload: OrderVoidPayload, db: Session = Depends(get_db), current_user=Depends(require_permissions('orders.void'))):
    try:
        _assert_order_action(db, order_id, 'void')
        pre_void = get_order(db, order_id)
        with consume_protected_approval(
            db,
            requester=current_user,
            payload=payload,
            approval_type='void',
            entity_type='order',
            entity_id=order_id,
            requested_reason=payload.reason,
        ) as grant:
            result = void_order(db, order_id, payload.reason, user_id=getattr(current_user, 'id', None), approved_by_user_id=grant['approved_by_user_id'], commit=False)
        if should_reverse_inventory_for_void(pre_void):
            enqueue_inventory_event(db, result, 'sale_voided', commit=False)
        enqueue_operations_event(
            db,
            'void.review_needed',
            f'void-review:{order_id}',
            title=f'POS void requires review #{order_id}',
            summary=payload.reason,
            priority='High',
            payload={'order': result, 'reason': payload.reason},
            subject_type='order',
            subject_id=order_id,
            external_user_id=getattr(current_user, 'id', None),
            commit=False,
        )
        db.commit()
        publish_void_kds_refresh(result)
        return result
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        db.rollback()
        raise


@router.get('/{order_id}/refunds')
def order_refunds(order_id: int, db: Session = Depends(get_db), user=Depends(require_permissions('orders.manage'))):
    try:
        return list_refunds(db, order_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post('/{order_id}/refunds')
def refund_order(order_id: int, payload: RefundCreate, db: Session = Depends(get_db), current_user=Depends(require_permissions('orders.manage'))):
    try:
        _assert_order_action(db, order_id, 'refund')
        order_before_refund = get_order(db, order_id)
        # Reject unsupported physical-return requests before interpreting them
        # as stock movements. Financial refunds remain stock-neutral by default.
        if payload.refund_mode != 'lines' and any(
            str(line.inventory_disposition or 'no_stock_change').strip().lower() != 'no_stock_change'
            for line in (payload.lines or [])
        ):
            raise ValueError('Physical returns require refund_mode=lines with explicit quantities.')
        return_lines = []
        order_lines = {int(line.get('id')): line for line in (order_before_refund.get('lines') or []) if line.get('id') is not None}
        for requested in (payload.lines or []):
            disposition = str(requested.inventory_disposition or 'no_stock_change').strip().lower()
            if disposition == 'no_stock_change':
                continue
            if disposition not in {'restore_stock', 'waste'}:
                raise ValueError('inventory_disposition must be one of: no_stock_change, restore_stock, waste.')
            if disposition == 'restore_stock':
                raise ValueError('Recipe-consumed items cannot restore ingredients; use a controlled finished-goods stock receipt.')
            if not requested.order_line_id or requested.quantity is None or requested.quantity <= 0:
                raise ValueError('Physical Inventory return requires an order line and positive quantity.')
            source_line = order_lines.get(int(requested.order_line_id))
            if not source_line:
                raise ValueError('Physical Inventory return references an unknown order line.')
            if not (source_line.get('sku_code') or source_line.get('external_sku_id')):
                raise ValueError('Physical Inventory return requires a mapped external product identifier.')
            return_lines.append({
                'external_product_id': source_line.get('sku_code') or source_line.get('external_sku_id'),
                'quantity': float(requested.quantity),
                'inventory_disposition': disposition,
                'catalog_item_id': source_line.get('catalog_item_id'),
                'item_name': source_line.get('item_name_snapshot'),
            })
        with consume_protected_approval(
            db,
            requester=current_user,
            payload=payload,
            approval_type='refund',
            entity_type='refund',
            entity_id=order_id,
            requested_reason=payload.reason_text or payload.reason_code or 'Refund',
        ):
            result = create_refund(db, order_id, payload, cashier_user_id=getattr(current_user, 'id', None), commit=False)
        order_after_refund = get_order(db, order_id)
        if should_reverse_inventory_for_refund(order_after_refund):
            enqueue_inventory_event(db, order_after_refund, 'sale_refunded', commit=False)
        refund_id = result.get('id') if isinstance(result, dict) else getattr(result, 'id', order_id)
        if return_lines:
            enqueue_inventory_event(db, order_after_refund, 'sale_returned', return_lines=return_lines, return_id=str(refund_id), commit=False)
        enqueue_operations_event(
            db,
            'refund.review_needed',
            f'refund-review:{refund_id}',
            title=f'POS refund requires review #{refund_id}',
            summary='A POS refund was created.',
            priority='High',
            payload={'refund': result, 'order_id': order_id},
            subject_type='refund',
            subject_id=refund_id,
            external_user_id=getattr(current_user, 'id', None),
            commit=False,
        )
        db.commit()
        # Notify kitchen clients only after the refund and its integration outbox
        # events have been durably committed.
        previous_kitchen_status = {
            int(line['id']): line.get('kitchen_status')
            for line in (order_before_refund.get('lines') or [])
            if line.get('id') is not None
        }
        kitchen_changed = any(
            previous_kitchen_status.get(int(line['id'])) != line.get('kitchen_status')
            for line in (order_after_refund.get('lines') or [])
            if line.get('id') is not None and int(line['id']) in previous_kitchen_status
        )
        if kitchen_changed:
            publish_refund_kds_refresh(db, order_id, refund_id)
        return result
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        db.rollback()
        raise
