"""Fictional fixtures and checks against the unchanged POS business models."""

import json
import random
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.db.database import Base
from app.models.entities import (
    CashMovement,
    CatalogItem,
    InHouseBookingSnapshot,
    Outlet,
    PosOrder,
    PosOrderLine,
    PosOrderPayment,
    Refund,
    Register,
    RegisterSession,
    Role,
    RoomChargePosting,
    SyncOutboxEvent,
    User,
)
from app.schemas.common import OrderCreate, OrderPayPayload, RegisterSessionClose, RegisterSessionOpen
from app.services.auth_service import hash_password
from app.services.permission_service import assign_user_roles, ensure_permissions_seed
from app.services.pos_service import close_register_session, create_order, open_register_session, pay_order


def engine_for(path):
    engine = create_engine("sqlite:///" + str(path), connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    return engine


def values(seed, mode):
    rng = random.Random(seed)
    # Each attempt has fresh figures, guest and reference; no real property data.
    price = Decimal(rng.choice(["100.04", "125.50", "185.00", "210.25"]))
    qty = rng.choice([2, 3, 4])
    total = (price * qty * Decimal("1.22")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return dict(
        date=datetime.now(ZoneInfo("Asia/Manila")).date().isoformat(),
        drawer="Practice Café Drawer",
        guest=rng.choice(["Alex Rivera", "Sam Flores", "Jamie Reyes"]),
        table="L1",
        target_table="L2",
        pax=2,
        item="Practice Club Sandwich",
        note="Sauce on the side; confirm with kitchen",
        qty=qty,
        price=str(price),
        total=str(total),
        float=str(rng.choice([500, 700, 1000])),
        received="2000.00",
        movement=str(rng.choice([50, 100, 150])),
        cash_part="100.00",
        reference="PR-" + seed[:8].upper(),
        room="201",
        mode=mode,
        discount="20.00",
        partial_refund="30.00",
        breakfast_actor_id=rng.randrange(100_000_000, 2_000_000_000),
    )


def prepare(path, lesson, fixture, role):
    if role == "cafe":
        fixture["item"] = "Practice Iced Chocolate"
        fixture["note"] = "No ice; confirm guest instruction"
    engine = engine_for(path)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        ensure_permissions_seed(db)
        actor = User(
            id=fixture["breakfast_actor_id"] if lesson["kind"].startswith("breakfast") else None,
            username="practice",
            full_name="Practice colleague",
            role=role,
            is_active=True,
            hashed_password=hash_password("Unused-Practice-Login-Only"),
            session_version=1,
        )
        db.add(actor)
        db.commit()
        role_row = db.query(Role).filter(Role.code == role).one()
        assign_user_roles(db, actor.id, [role_row.id])
        outlet = Outlet(code="PRACTICE", name="Practice Café", business_unit="F&B")
        db.add(outlet)
        db.flush()
        drawer = Register(
            outlet_id=outlet.id,
            code="PRACTICE",
            name=fixture["drawer"],
            accounting_financial_account_id=1,
            accounting_financial_account_code="PRACTICE-CASH",
            is_active=True,
        )
        db.add(drawer)
        item = CatalogItem(
            menu_item_name=fixture["item"],
            display_name=fixture["item"],
            sku_code="PRACTICE-SANDWICH",
            category_name="Practice Menu",
            module_slug="restaurant",
            prep_station="cafe" if role == "cafe" else "kitchen",
            price=fixture["price"],
            tax_rate="0.12",
            service_charge_rate="0.10",
            is_active=True,
            is_available=True,
        )
        db.add(item)
        db.add(
            CatalogItem(
                menu_item_name="Practice Iced Tea",
                display_name="Practice Iced Tea",
                sku_code="PRACTICE-TEA",
                category_name="Practice Drinks",
                module_slug="bar",
                prep_station="cafe" if role == "cafe" else "bar",
                price="75",
                tax_rate="0",
                service_charge_rate="0",
                is_active=True,
                is_available=True,
            )
        )
        db.commit()
        if lesson["kind"] == "modifier":
            item.modifier_groups_json = json.dumps(
                [{"id": "extras", "label": "Extras", "mode": "multi", "options": [{"label": "Extra cheese", "price_delta": "25.00"}]}]
            )
            db.commit()
        fixture.update(actor=actor.id, register=drawer.id, item_id=item.id)
        kind = lesson["kind"]
        if kind.startswith("breakfast"):
            from training.breakfast import prepare_breakfast
            fixture["breakfast_role"] = role
            result = prepare_breakfast(db, fixture, kind)
            db.close()
            engine.dispose()
            return result
        if kind not in {"open", "final"}:
            session = open_register_session(
                db,
                RegisterSessionOpen(
                    register_id=drawer.id, business_date=fixture["date"], opening_float=fixture["float"], shift_name="Practice"
                ),
                actor.id,
            )
            fixture["session"] = session["id"]
            if kind not in {"order", "availability", "takeout", "modifier"} and lesson["id"] not in {"find-work", "wrong-drawer"}:
                qty = 1 if kind == "edit" else fixture["qty"]
                order = create_order(
                    db,
                    OrderCreate(
                        register_session_id=session["id"],
                        guest_name=fixture["guest"],
                        service_area="Lobby",
                        table_label=fixture["table"],
                        seat_count=fixture["pax"],
                        note=fixture["note"],
                        lines=[dict(catalog_item_id=item.id, quantity=qty, note=fixture["note"])],
                    ),
                    actor.id,
                )
                fixture["order"] = order["id"]
                fixture["total"] = str(order["total_amount"])
                fixture["line"] = order["lines"][0]["id"]
                if kind in {"refund", "partialrefund", "close", "variance"} or lesson["id"] in {
                    "daily-indicators",
                    "receipt",
                    "document-label",
                    "digital-proof",
                    "refund-stock",
                    "uncertain-payment",
                    "reopen",
                }:
                    pay_order(
                        db,
                        order["id"],
                        OrderPayPayload(
                            payments=[dict(tender_type="cash", amount_applied=order["total_amount"], amount_received=order["total_amount"])]
                        ),
                        actor.id,
                    )
                if kind == "merge":
                    target = create_order(
                        db,
                        OrderCreate(
                            register_session_id=session["id"],
                            guest_name=fixture["guest"],
                            service_area="Lobby",
                            table_label=fixture["target_table"],
                            lines=[dict(catalog_item_id=item.id, quantity=1)],
                        ),
                        actor.id,
                    )
                    fixture["target_order"] = target["id"]
                if kind == "kitchenfinal":
                    second = create_order(
                        db,
                        OrderCreate(
                            register_session_id=session["id"],
                            guest_name="Morgan Santos",
                            service_area="Lobby",
                            table_label=fixture["target_table"],
                            lines=[dict(catalog_item_id=2, quantity=2, note="No ice")],
                        ),
                        actor.id,
                    )
                    fixture["second_order"] = second["id"]
                if lesson["id"] == "reopen":
                    actual = Decimal(fixture["float"]) + Decimal(fixture["total"])
                    close_register_session(
                        db,
                        session["id"],
                        RegisterSessionClose(closing_actual_cash=actual, sign_off_name="Practice cashier", sign_off_role="Cashier"),
                        actor.id,
                    )
        fixture["count"] = str(Decimal(fixture["float"]) + Decimal(fixture["total"]))
        if kind == "variance":
            fixture["count"] = str(Decimal(fixture["count"]) - Decimal("20"))
        remainder = int(Decimal(fixture["count"]) * 100)
        pieces = []
        for cents in (100000, 50000, 20000, 10000, 5000, 2000, 1000, 500, 100, 25, 10, 5, 1):
            quantity, remainder = divmod(remainder, cents)
            if quantity:
                pieces.append(f"{quantity} × ₱{Decimal(cents) / 100:.2f}")
        fixture["denominations"] = "; ".join(pieces)
        db.add(
            InHouseBookingSnapshot(
                stay_date=fixture["date"],
                room_number=fixture["room"],
                guest_label=fixture["guest"],
                guest_name=fixture["guest"],
                beds24_booking_id="PRACTICE-201",
                is_active=True,
            )
        )
        db.flush()
        if lesson["id"] in {"wrong-guest", "folio-status"}:
            pay_order(
                db,
                fixture["order"],
                OrderPayPayload(
                    payments=[
                        dict(
                            tender_type="room_charge",
                            amount_applied=fixture["total"],
                            room_charge_room_number=fixture["room"],
                            room_charge_guest_label=fixture["guest"],
                            room_charge_booking_snapshot_id=1,
                            room_charge_service_type="room_service",
                            room_charge_booking_date=fixture["date"],
                            room_charge_service_date=fixture["date"],
                        )
                    ]
                ),
                actor.id,
            )
            if lesson["id"] == "wrong-guest":
                db.query(RoomChargePosting).filter(RoomChargePosting.order_id == fixture["order"]).one().guest_label = "Taylor Cruz"
        if lesson["id"] == "sync-review":
            queued = db.query(SyncOutboxEvent).first()
            if queued:
                queued.status = "failed"
                queued.last_error = "Practice connection unavailable; supervisor review needed."
        db.commit()
    engine.dispose()
    return fixture


def verify(db, lesson, fixture, events):
    kind = lesson["kind"]
    if kind.startswith("breakfast"):
        from training.breakfast import verify_breakfast
        return verify_breakfast(db, lesson, fixture)
    actual = []

    def check(ok, message):
        actual.append({"passed": bool(ok), "message": message})

    writes = [e for e in events if e["method"] not in {"GET", "HEAD"} and 200 <= e["status"] < 300]
    if kind == "read":
        prefix = {
            "/dashboard": "/api/dashboard",
            "/kitchen": "/api/kitchen/tickets",
            "/sessions": "/api/register-sessions",
            "/pos": "/api/catalog/items",
            "/orders": "/api/orders",
            "/room-charges": "/api/room-charges",
            "/recipes": "/api/recipes",
            "/sync": "/api/sync/outbox",
        }[lesson["route"]]
        check(
            any(e["method"] == "GET" and e["status"] == 200 and e["path"].startswith(prefix) for e in events),
            "Open the assigned practice screen before checking your answer.",
        )
        if lesson["id"] == "acknowledge":
            check(any(e["method"] == "GET" and e["status"] == 200 and e["path"] == f"/api/recipes/ticket/{fixture['line']}" for e in events),
                  "Open the Recipe for your assigned ticket; a ticket list alone is not the recipe check.")
        return actual
    check(bool(writes), "Save the assigned work in the POS screen before checking it.")
    session = (
        db.query(RegisterSession).filter(RegisterSession.register_id == fixture["register"]).order_by(RegisterSession.id.desc()).first()
    )
    orders = db.query(PosOrder).order_by(PosOrder.id).all()
    order = db.get(PosOrder, fixture.get("order")) if fixture.get("order") else (orders[-1] if orders else None)
    if kind == "open":
        check(
            session
            and session.status == "open"
            and session.business_date == fixture["date"]
            and session.opening_float == Decimal(fixture["float"]),
            "Open the assigned drawer with the counted float and correct date.",
        )
    elif kind in {"takeout", "modifier"}:
        check(len(orders) == 1 and order and order.guest_name == fixture["guest"], "Keep one order for the assigned guest.")
        check(
            order
            and len(order.lines) == 1
            and order.lines[0].quantity == fixture["qty"]
            and order.lines[0].catalog_item_id == fixture["item_id"],
            "Save the assigned item and quantity.",
        )
        check(
            order and any(fixture["note"].casefold() in str(line.note or "").casefold() for line in order.lines),
            "Save the assigned special instruction.",
        )
        if kind == "takeout":
            check(order and order.order_type == "takeout", "Save this as a takeout order.")
        else:
            check(
                order and order.lines[0].unit_price == Decimal(fixture["price"]) + 25 and "Extra cheese" in str(order.lines[0].note or ""),
                "Use the Extra cheese option with its price and kitchen instruction.",
            )
    elif kind == "discount":
        check(
            order.discount_amount == Decimal(fixture["discount"]) and order.lines[0].unit_price == Decimal(fixture["price"]),
            "Apply the assigned whole-line discount without changing the catalog price.",
        )
    elif kind in {"order", "edit"}:
        check(
            len(orders) == 1
            and order
            and order.table_label == fixture["table"]
            and order.guest_name == fixture["guest"]
            and order.seat_count == fixture["pax"],
            "Keep one order with the assigned table, guest and guest count.",
        )
        check(
            order
            and len(order.lines) == 1
            and order.lines[0].catalog_item_id == fixture["item_id"]
            and order.lines[0].quantity == fixture["qty"]
            and order.status in {"draft", "held"},
            "Save the assigned item and quantity as an unpaid order.",
        )
        check(
            order and any(fixture["note"].casefold() in str(line.note or "").casefold() for line in order.lines),
            "Save the special instruction on the order.",
        )
    elif kind == "hold":
        check(
            any("/hold" in e["path"] for e in writes) and order.status == "draft",
            "Hold and then resume the same order; leave it saved as a draft.",
        )
    elif kind == "transfer":
        check(len(orders) == 1 and order.table_label == fixture["target_table"], "Move the existing order to the assigned table.")
    elif kind == "merge":
        check(
            order.status == "merged" and len(db.get(PosOrder, fixture["target_order"]).lines) == 2,
            "Merge the source into the assigned destination and retain both sets of items.",
        )
    elif kind in {"cash", "change", "split", "room"}:
        check(
            order and order.status == ("folio_pending" if kind == "room" else "paid"),
            "Complete the assigned payment and check the saved order status.",
        )
        payments = db.query(PosOrderPayment).filter(PosOrderPayment.order_id == fixture["order"]).all()
        if kind == "split":
            check(
                {p.tender_type for p in payments} == {"cash", "gcash"} and len(payments) == 2, "Use one cash tender and one GCash tender."
            )
            check(
                any(p.tender_type == "cash" and p.amount_applied == Decimal(fixture["cash_part"]) for p in payments)
                and any(
                    p.tender_type == "gcash" and p.reference_no == fixture["reference"] and p.accounting_financial_account_id == 2
                    for p in payments
                ),
                "Check the cash share, GCash receiving account and reference.",
            )
        elif kind == "room":
            check(
                len(payments) == 1
                and payments[0].tender_type == "room_charge"
                and db.query(RoomChargePosting)
                .filter(RoomChargePosting.order_id == order.id, RoomChargePosting.room_number == fixture["room"])
                .count()
                == 1,
                "Choose the matching room charge, rather than a cash tender.",
            )
        else:
            check(
                len(payments) == 1 and payments[0].tender_type == "cash" and payments[0].amount_applied == order.total_amount,
                "Record one cash payment for the amount due.",
            )
            if kind == "change":
                check(bool(payments) and payments[0].amount_received == Decimal(fixture["received"]), "Record the cash actually received.")
    elif kind in {"ack", "prep", "partial", "serve", "kitchenfinal"}:
        lines = db.query(PosOrderLine).all() if kind == "kitchenfinal" else [db.get(PosOrderLine, fixture["line"])]
        target = {"ack": "acknowledged", "prep": "in_progress", "partial": "in_progress", "serve": "served", "kitchenfinal": "served"}[kind]
        check(all(line.kitchen_status == target for line in lines), "Update the assigned ticket to the requested work status.")
        if kind == "partial":
            check(
                lines[0].ready_quantity == 1 and lines[0].item_readiness == "partial",
                "Keep only one item ready and leave the remaining quantity unfinished.",
            )
    elif kind == "void":
        check(
            order.status == "voided" and "duplicate" in str(order.void_reason or "").casefold(),
            "Void the correct unpaid order with the duplicate-order reason.",
        )
    elif kind in {"refund", "partialrefund"}:
        refunds = db.query(Refund).filter(Refund.order_id == fixture["order"]).all()
        check(
            len(refunds) == 1
            and refunds[0].refunded_amount == (Decimal(fixture["partial_refund"]) if kind == "partialrefund" else order.total_amount),
            "Save one refund for the assigned amount, linked to the original paid sale.",
        )
    elif kind in {"paidin", "paidout", "drop"}:
        movement = {"paidin": "paid_in", "paidout": "paid_out", "drop": "safe_drop"}[kind]
        rows = db.query(CashMovement).filter(CashMovement.movement_type == movement).all()
        check(
            len(rows) == 1 and rows[0].amount == Decimal(fixture["movement"]) and rows[0].reference_no == fixture["reference"],
            "Save one movement for the assigned amount and reference.",
        )
        if kind == "drop":
            check(bool(rows) and rows[0].to_accounting_financial_account_id == 3, "Use Practice Safe as the destination.")
    elif kind in {"close", "variance"}:
        check(
            session.status == "closed" and session.closing_actual_cash == Decimal(fixture["count"]) and bool(session.close_sign_off_name),
            "Close the assigned drawer with the actual count and sign-off.",
        )
        if kind == "variance":
            check(bool(session.variance_note), "Keep a variance note explaining the recount and supervisor handover.")
    elif kind == "availability":
        check(db.get(CatalogItem, fixture["item_id"]).availability_override is False, "Save the assigned item as unavailable.")
    elif kind == "final":
        check(
            session
            and session.status == "closed"
            and session.opening_float == Decimal(fixture["float"])
            and session.closing_actual_cash == Decimal(fixture["count"]),
            "Open and close the assigned drawer with the correct physical counts.",
        )
        check(
            len(orders) == 1 and order.status == "paid" and order.guest_name == fixture["guest"] and order.table_label == fixture["table"],
            "Save one paid sale for the assigned guest and table.",
        )
        check(
            order
            and len(order.lines) == 1
            and order.lines[0].quantity == fixture["qty"]
            and order.lines[0].catalog_item_id == fixture["item_id"],
            "Keep the assigned item and quantity on the sale.",
        )
        check(
            len(db.query(PosOrderPayment).all()) == 1 and all(p.tender_type == "cash" for p in db.query(PosOrderPayment).all()),
            "Take the assigned exact-cash payment once.",
        )
    return actual
