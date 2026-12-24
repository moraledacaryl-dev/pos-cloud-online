"""Local-only breakfast practice service. No configuration, HTTP, or real booking data."""

import json
import uuid
from decimal import Decimal

from sqlalchemy import text

from app.models.entities import CatalogItem, InHouseBookingSnapshot, PosOrder, PosOrderPayment
from app.schemas.common import OrderPayPayload, RegisterSessionOpen
from app.services.breakfast_orders import BreakfastCreate, BreakfastQuoteChanged, create_breakfast_order
from app.services.pos_service import open_register_session, pay_order

BOOKING = 7001
BOOKING_KEY = "training:7001"
PRICE = Decimal("225.00")
COUNT = 2


def setup_gateway(db):
    db.execute(text("CREATE TABLE IF NOT EXISTS training_breakfast_reservations "
                    "(id TEXT PRIMARY KEY, payload TEXT NOT NULL, authorization TEXT NOT NULL)"))


def reservations(db):
    return [json.loads(row[0]) for row in db.execute(text("SELECT authorization FROM training_breakfast_reservations"))]


def allowance(db, fixture):
    used = sorted({c["guest_slot"] for row in reservations(db) for c in row["choices"]})
    available = [slot for slot in range(1, COUNT + 1) if slot not in used]
    return {"booking_id": BOOKING, "room_name": "Practice Room 201", "service_date": fixture["date"],
            "included_count": COUNT, "included_remaining": len(available), "additional_price": str(PRICE),
            "available_included_slots": available, "used_slots": used}


def gateway(db, fixture):
    def local(path, body=None):
        if path != "reserve" or not body:
            raise ValueError("Training can only reserve a fictional breakfast.")
        if body["booking_id"] != BOOKING or body["service_date"] != fixture["date"] or body["actor_id"] != fixture["actor"]:
            raise ValueError("Choose the assigned practice booking, date and account.")
        request_id = body["client_request_id"]
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":"))
        previous = db.execute(text("SELECT payload,authorization FROM training_breakfast_reservations WHERE id=:id"),
                              {"id": request_id}).first()
        if previous:
            if previous[0] != encoded:
                raise ValueError("Retry the original unchanged breakfast request.")
            return json.loads(previous[1])
        choices = body["choices"]
        if any(x["charge_kind"] == "additional" for x in choices):
            if body["expected_additional_price"] is None or Decimal(body["expected_additional_price"]) != PRICE:
                raise BreakfastQuoteChanged("Breakfast price changed. Refresh and review before sending. No reservation was created.")
        used = set(allowance(db, fixture)["used_slots"])
        slots = [x["guest_slot"] for x in choices]
        if len(slots) != len(set(slots)) or used.intersection(slots):
            raise ValueError("A guest slot has already been reserved.")
        if any((x["guest_slot"] <= COUNT) != (x["charge_kind"] == "included") for x in choices):
            raise ValueError("Choose an included slot or add a separate paid guest.")
        priced = [{**x, "base_price": str(Decimal("0.00") if x["charge_kind"] == "included" else PRICE)} for x in choices]
        result = {"reservation_id": request_id, "booking_id": BOOKING, "service_date": fixture["date"],
                  "choices": priced, "extras": body["extras"], "base_total": str(sum((Decimal(x["base_price"]) for x in priced), Decimal("0.00"))),
                  "additional_price_snapshot": str(PRICE), "booking_key": BOOKING_KEY, "room_name": "Practice Room 201", "state": "reserved"}
        db.execute(text("INSERT INTO training_breakfast_reservations(id,payload,authorization) VALUES(:id,:payload,:authorization)"),
                   {"id": request_id, "payload": encoded, "authorization": json.dumps(result)})
        return result
    return local


def prepare_breakfast(db, fixture, kind):
    setup_gateway(db)
    items = []
    for name, sku, category, station, price, mods in [
        ("Practice Pancakes", "PRACTICE-BF-A", "All-Day Breakfast", "kitchen", "180", [
            {"id": "upgrade", "label": "Upgrade", "mode": "single", "options": [{"label": "Extra egg", "price_delta": "35.00"}]}]),
        ("Practice Sunshine Toast", "PRACTICE-BF-B", "All-Day Breakfast", "kitchen", "190", []),
        ("Practice Coffee", "PRACTICE-BF-C", "Drinks", "cafe", "80", []),
    ]:
        item = CatalogItem(menu_item_name=name, display_name=name, sku_code=sku, category_name=category,
                           module_slug="restaurant", prep_station=station, price=price, tax_rate="0", service_charge_rate="0",
                           is_active=True, is_available=True, modifier_groups_json=json.dumps(mods))
        db.add(item)
        items.append(item)
    db.flush()
    session = open_register_session(db, RegisterSessionOpen(register_id=fixture["register"], business_date=fixture["date"],
                                    opening_float=fixture["float"], shift_name="Breakfast practice"), fixture["actor"])
    snap = InHouseBookingSnapshot(stay_date=fixture["date"], room_number="201", guest_name="Practice guest",
                                  guest_label="Practice guest", source="accounting_booking_sync",
                                  beds24_booking_id=BOOKING_KEY, is_active=True)
    db.add(snap)
    db.flush()
    fixture.update(session=session["id"], breakfast_booking=BOOKING, breakfast_meal=items[0].id,
                   breakfast_meal_two=items[1].id, breakfast_extra=items[2].id, breakfast_folio=snap.id,
                   breakfast_price=str(PRICE), breakfast_total="340.00")
    db.commit()
    if kind == "breakfastkitchen":
        payload = BreakfastCreate(client_request_id=str(uuid.uuid4()), register_session_id=fixture["session"],
                                  booking_id=BOOKING, service_date=fixture["date"], expected_additional_price=PRICE,
                                  choices=[
                                      {"guest_slot": 1, "charge_kind": "included", "catalog_item_id": fixture["breakfast_meal"], "note": "No butter"},
                                      {"guest_slot": 2, "charge_kind": "included", "catalog_item_id": fixture["breakfast_meal_two"], "note": "Egg well done"},
                                      {"guest_slot": 3, "charge_kind": "additional", "catalog_item_id": fixture["breakfast_meal"], "note": "No syrup",
                                       "modifiers": [{"id": "upgrade", "labels": ["Extra egg"]}]},
                                  ], extras=[{"catalog_item_id": fixture["breakfast_extra"], "quantity": 1}])
        order = create_breakfast_order(db, payload, fixture["actor"], gateway=gateway(db, fixture))
        pay_order(db, order["id"], OrderPayPayload(payments=[{"tender_type": "cash", "amount_applied": "340.00",
                  "amount_received": "340.00", "accounting_financial_account_id": 1}]), fixture["actor"])
        fixture.update(order=order["id"], breakfast_lines=[line["id"] for line in order["lines"]])
    db.commit()
    return fixture


def verify_breakfast(db, lesson, fixture):
    checks = []
    def check(ok, msg):
        checks.append({"passed": bool(ok), "message": msg})
    orders = db.query(PosOrder).filter(PosOrder.breakfast_booking_key == BOOKING_KEY).all()
    if lesson["kind"] == "breakfastcash":
        check(len(orders) == 1, "Save one breakfast ticket; do not duplicate it.")
        order = orders[0] if len(orders) == 1 else None
        check(order and order.total_amount == Decimal(fixture["breakfast_total"]), "Check the included meal, current extra breakfast fee, upgrade and coffee.")
        saved = reservations(db)
        check(len(saved) == 1 and allowance(db, fixture)["available_included_slots"] == [2], "Leave the second included guest slot available.")
        choices = saved[0]["choices"] if len(saved) == 1 else []
        extras = saved[0]["extras"] if len(saved) == 1 else []
        check(len(extras) == 1 and extras[0]["catalog_item_id"] == fixture["breakfast_extra"] and extras[0]["quantity"] == 1,
              "Add exactly one Practice Coffee as a separate item.")
        check(any(x["guest_slot"] == 1 and x["catalog_item_id"] == fixture["breakfast_meal"] and x["note"] == "No butter" for x in choices),
              "Record Guest 1's pancakes and note No butter.")
        check(any(x["guest_slot"] == 3 and x["catalog_item_id"] == fixture["breakfast_meal"] and x["note"] == "No syrup"
                  and x["modifiers"] == [{"id": "upgrade", "labels": ["Extra egg"]}] for x in choices),
              "Record Guest 3's own pancakes, extra egg and note No syrup.")
        check(order and order.status in {"paid", "folio_pending"} and db.query(PosOrderPayment).filter_by(order_id=order.id).count() == 1,
              "Complete one payment or charge only the same verified guest room.")
    else:
        order = db.get(PosOrder, fixture["order"])
        lines = {line.id: line for line in order.lines} if order else {}
        planned = fixture["breakfast_lines"]
        check(len(lines) == 4 and all("Guest " in str(lines[i].note) for i in planned[:3]), "Keep each guest's own note.")
        target = planned[3] if fixture.get("breakfast_role") == "cafe" else planned[0]
        check(lines[target].kitchen_status == "served", "Start, prepare, mark ready and hand off the assigned item only.")
        check(all(lines[i].kitchen_status in {"queued", "acknowledged"} for i in planned if i != target),
              "Leave the other guest and station lines unchanged.")
    return checks
