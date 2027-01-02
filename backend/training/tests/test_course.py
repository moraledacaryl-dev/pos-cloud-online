import hashlib
import json
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from training.curriculum import BY_ID, LESSONS, ROLES


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def enrol(client, role="manager", name="Practice learner"):
    return ok(client.post("/api/training/enrol", json={"name": name, "role": role, "pin": "Practice-123"}))


def begin(client, lesson, mode="guided"):
    attempt = ok(client.post("/api/training/start", json={"lesson": lesson, "mode": mode}))
    client.headers["X-POS-Training-Attempt"] = attempt["id"]
    return attempt


def fixture(app, client):
    learner = app.state.store.identify(client.cookies["pos_training_person"])
    return app.state.store.attempt(learner)["fixture"]


def answer(client, attempt):
    key = hashlib.sha256((attempt["id"] + BY_ID[attempt["lesson"]]["correct"]).encode()).hexdigest()[:24]
    ok(client.post("/api/training/draft", json={"answer": key, "note": "I would like the trainer to observe my handover."}))


def solve(app, client, attempt):
    f = fixture(app, client)
    kind = BY_ID[attempt["lesson"]]["kind"]
    oid = f.get("order")

    def post(path, data):
        return ok(client.post("/api" + path, json=data))

    def put(path, data):
        return ok(client.put("/api" + path, json=data))

    lines = [dict(catalog_item_id=f["item_id"], quantity=f["qty"], note=f["note"])]
    if kind == "read":
        path = {
            "/dashboard": "/dashboard/summary",
            "/kitchen": "/kitchen/tickets",
            "/pos": "/catalog/items",
            "/orders": "/orders",
            "/sessions": "/register-sessions",
            "/room-charges": "/room-charges",
            "/recipes": "/recipes",
            "/sync": "/sync/outbox",
        }[attempt["route"]]
        ok(client.get("/api" + path))
    elif kind == "open":
        post(
            "/register-sessions/open",
            dict(register_id=f["register"], business_date=f["date"], opening_float=f["float"], shift_name="Practice"),
        )
    elif kind in {"order", "edit", "takeout", "modifier", "discount"}:
        data = dict(guest_name=f["guest"], service_area="Lobby", table_label=f["table"], seat_count=f["pax"], note=f["note"], lines=lines)
        if kind == "takeout":
            data["order_type"] = "takeout"
        if kind == "modifier":
            data["lines"][0]["modifiers"] = [{"id": "extras", "labels": ["Extra cheese"]}]
            data["lines"][0]["note"] = "Extras: Extra cheese · " + f["note"]
        if kind == "discount":
            data["lines"][0]["discount_amount"] = f["discount"]
        if kind in {"order", "takeout", "modifier"}:
            post("/orders", dict(**data, register_session_id=f["session"]))
        else:
            put(f"/orders/{oid}", data)
    elif kind == "hold":
        post(f"/orders/{oid}/hold", {})
        post(f"/orders/{oid}/resume", {})
        put(f"/orders/{oid}", dict(lines=lines))
    elif kind in {"transfer", "merge"}:
        post(
            f"/orders/{oid}/" + ("transfer-table" if kind == "transfer" else "merge-table"),
            dict(target_table_label=f["target_table"], target_service_area="Lobby"),
        )
    elif kind in {"cash", "change", "split", "room"}:
        total = Decimal(f["total"])
        payments = [dict(tender_type="cash", amount_applied=str(total), amount_received=f["received"] if kind == "change" else str(total))]
        if kind == "split":
            payments = [
                dict(tender_type="cash", amount_applied=f["cash_part"], amount_received=f["cash_part"]),
                dict(
                    tender_type="gcash",
                    amount_applied=str(total - Decimal(f["cash_part"])),
                    amount_received=str(total - Decimal(f["cash_part"])),
                    accounting_financial_account_id=2,
                    reference_no=f["reference"],
                ),
            ]
        if kind == "room":
            payments = [
                dict(
                    tender_type="room_charge",
                    amount_applied=str(total),
                    room_charge_room_number=f["room"],
                    room_charge_guest_label=f["guest"],
                    room_charge_booking_snapshot_id=1,
                    room_charge_service_type="room_service",
                    room_charge_booking_date=f["date"],
                    room_charge_service_date=f["date"],
                )
            ]
        post(f"/orders/{oid}/pay", dict(payments=payments))
    elif kind in {"ack", "prep", "partial", "serve", "kitchenfinal"}:
        statuses = {
            "ack": ["acknowledged"],
            "prep": ["acknowledged", "in_progress"],
            "partial": ["in_progress"],
            "serve": ["in_progress", "ready", "served"],
            "kitchenfinal": ["acknowledged", "in_progress", "ready", "served"],
        }[kind]
        rows = ok(client.get("/api/kitchen/tickets")) if kind == "kitchenfinal" else [dict(id=f["line"])]
        # Source ticket serializer may group lines; inspect all fixture lines directly for this API regression.
        if kind == "kitchenfinal":
            from app.models.entities import PosOrderLine
            from training.scenarios import engine_for

            engine = engine_for(app.state.store.root / ("attempt-" + attempt["id"] + ".sqlite"))
            with Session(engine) as db:
                rows = [dict(id=r.id) for r in db.query(PosOrderLine).all()]
            engine.dispose()
        for row in rows:
            for status in statuses:
                payload = dict(kitchen_status=status)
                if kind == "partial":
                    payload.update(ready_quantity=1, item_readiness="partial")
                post(f"/kitchen/lines/{row['id']}/status", payload)
    elif kind == "void":
        post(f"/orders/{oid}/void", dict(reason="Duplicate order"))
    elif kind in {"refund", "partialrefund"}:
        post(
            f"/orders/{oid}/refunds",
            dict(
                refund_mode="amount" if kind == "partialrefund" else "full",
                amount=f["partial_refund"] if kind == "partialrefund" else None,
                reason_code="other",
                reason_text="Order not supplied",
            ),
        )
    elif kind in {"paidin", "paidout", "drop"}:
        post(
            "/cash-movements",
            dict(
                register_session_id=f["session"],
                movement_type={"paidin": "paid_in", "paidout": "paid_out", "drop": "safe_drop"}[kind],
                direction="in" if kind == "paidin" else "out",
                amount=f["movement"],
                category="Supplies",
                note="Extra change fund" if kind == "paidin" else "Ice delivery" if kind == "paidout" else "Counted handover to safe",
                reference_no=f["reference"],
                to_accounting_financial_account_id=3 if kind == "drop" else None,
            ),
        )
    elif kind in {"close", "variance"}:
        post(
            f"/register-sessions/{f['session']}/close",
            dict(
                closing_actual_cash=f["count"],
                sign_off_name="Practice cashier",
                sign_off_role="Cashier",
                variance_note="Recounted; supervisor informed" if kind == "variance" else None,
            ),
        )
    elif kind == "availability":
        put(f"/catalog/items/{f['item_id']}", dict(availability_override=False))
    elif kind == "final":
        session = post("/register-sessions/open", dict(register_id=f["register"], business_date=f["date"], opening_float=f["float"]))
        order = post("/orders", dict(register_session_id=session["id"], guest_name=f["guest"], table_label=f["table"], lines=lines))
        post(
            f"/orders/{order['id']}/pay",
            dict(payments=[dict(tender_type="cash", amount_applied=order["total_amount"], amount_received=order["total_amount"])]),
        )
        post(
            f"/register-sessions/{session['id']}/close",
            dict(closing_actual_cash=f["count"], sign_off_name="Practice cashier", sign_off_role="Cashier"),
        )
    else:
        raise AssertionError(kind)
    answer(client, attempt)
    checked = ok(client.post("/api/training/check", json={}))
    assert checked["status"] == "passed", json.dumps(checked["result"])
    return checked


@pytest.mark.parametrize("role", list(ROLES))
def test_complete_role_course_uses_real_pos_records(training, role):
    app, client, _ = training
    enrol(client, role)
    assigned = [row for row in LESSONS if role in row["roles"]]
    for lesson in assigned:
        for mode in ["review"] if lesson["kind"] == "read" else ["guided", "assisted", "independent"]:
            attempt = begin(client, lesson["id"], mode)
            solve(app, client, attempt)
    report = ok(client.get("/api/training/me"))
    assert report["course_complete"]
    assert report["status"] == "Ready for trainer review"
    assert set(report["completed"]) == {row["id"] for row in assigned}


def test_no_clickthrough_or_hint_credit(training):
    app, client, _ = training
    enrol(client, "cashier")
    attempt = begin(client, "cash-sale")
    answer(client, attempt)
    assert ok(client.post("/api/training/check", json={}))["status"] == "active"
    assert client.post("/api/training/start", json={"lesson": "cash-sale", "mode": "independent"}).status_code == 409
    solve(app, client, attempt)
    assisted = begin(client, "cash-sale", "assisted")
    solve(app, client, assisted)
    independent = begin(client, "cash-sale", "independent")
    ok(client.post("/api/training/hint", json={}))
    f = fixture(app, client)
    ok(
        client.post(
            f"/api/orders/{f['order']}/pay",
            json={"payments": [{"tender_type": "cash", "amount_applied": f["total"], "amount_received": f["total"]}]},
        )
    )
    answer(client, independent)
    assert ok(client.post("/api/training/check", json={}))["status"] == "passed_with_help"
    assert "cash-sale" not in ok(client.get("/api/training/me"))["completed"]


def test_wrong_amount_and_duplicate_order_do_not_pass(training):
    app, client, _ = training
    enrol(client, "cashier")
    attempt = begin(client, "table-order")
    f = fixture(app, client)
    ok(
        client.post(
            "/api/orders",
            json={
                "register_session_id": f["session"],
                "guest_name": f["guest"],
                "table_label": f["table"],
                "seat_count": f["pax"],
                "note": f["note"],
                "lines": [{"catalog_item_id": f["item_id"], "quantity": 1}],
            },
        )
    )
    answer(client, attempt)
    result = ok(client.post("/api/training/check", json={}))
    assert result["status"] == "active"
    assert any(not x["passed"] for x in result["result"]["checks"])


def test_saved_attempts_and_cross_tab_binding(training):
    app, client, _ = training
    enrol(client, "cashier")
    first = begin(client, "cash-sale")
    ok(client.post("/api/training/draft", json={"note": "Please review my handover.", "answer": "", "step": 2}))
    second = begin(client, "table-order")
    client.headers["X-POS-Training-Attempt"] = first["id"]
    assert client.post("/api/orders", json={}).status_code == 409
    assert client.get("/api/catalog/items").status_code == 409
    resumed = ok(client.post("/api/training/resume", json={"id": first["id"]}))
    client.headers["X-POS-Training-Attempt"] = first["id"]
    assert resumed["note"] == "Please review my handover."
    assert resumed["step"] == 2
    assert second["id"] != first["id"]


def test_role_boundaries_and_setup_delivery_refused(training):
    app, client, _ = training
    enrol(client, "cashier")
    attempt = begin(client, "cash-sale")
    assert client.post("/api/training/start", json={"lesson": "void", "mode": "guided"}).status_code == 403
    assert client.post("/api/sync/run", json={}).status_code == 403
    assert client.post("/api/seed", json={}).status_code == 403
    assert client.post("/api/auth/login", json={}).status_code == 403
    assert client.post("/api/auth/change-password", json={}).status_code == 403
    assert client.put("/api/system-settings", json={}).status_code == 403
    assert client.get("/api/users").status_code in {403, 404}
    assert client.get("/api/registers/accounting-accounts").status_code == 403
    assert all("correct" not in row and "wrong" not in row for row in ok(client.get("/api/training/catalogue"))["lessons"])
    assert attempt["mode"] == "guided"


def test_csrf_and_trainer_gate(training):
    app, client, root = training
    enrol(client, "cashier")
    begin(client, "cash-sale")
    assert client.post("/api/training/draft", headers={"Origin": "https://outside.example"}, json={}).status_code == 403
    assert client.get("/api/training/trainer").status_code == 403
    headers = {"X-Training-Trainer": (root / "trainer-key").read_text()}
    reports = ok(client.get("/api/training/trainer", headers=headers))
    learner = reports[0]["learner"]["id"]
    assert (
        client.post(
            "/api/training/review",
            headers=headers,
            json={"learner": learner, "decision": "approved", "note": "Observed", "reviewer": "Trainer"},
        ).status_code
        == 409
    )
    assert client.post("/api/training/start", json={"lesson": "shift-final", "mode": "guided"}).status_code == 409


def test_trainer_reset_preserves_history_and_requires_new_signin(training):
    app, client, root = training
    learner = enrol(client, "cashier")
    attempt = begin(client, "paid-in")
    ok(client.post("/api/training/draft", json={"note": "Keep my note", "step": 1}))
    key = {"X-Training-Trainer": (root / "trainer-key").read_text()}
    assert client.post("/api/training/reset-passcode", json={"learner": learner["id"], "passcode": "Replacement-123"}).status_code == 403
    ok(client.post("/api/training/reset-passcode", headers=key, json={"learner": learner["id"], "passcode": "Replacement-123"}))
    assert client.get("/api/training/me").status_code == 401
    ok(client.post("/api/training/sign-in", json={"name": learner["name"], "pin": "Replacement-123"}))
    me = ok(client.get("/api/training/me"))
    assert me["attempt"]["id"] == attempt["id"] and me["attempt"]["note"] == "Keep my note"


def test_workspace_is_not_payment_evidence_and_wrong_tabs_cannot_save(training):
    app, client, _ = training
    enrol(client, "cashier")
    attempt = begin(client, "cash-sale")
    ok(client.post("/api/training/workspace", json={"route": "/pos", "state": {"status": "paid", "cart": []}}))
    answer(client, attempt)
    assert ok(client.post("/api/training/check", json={}))["status"] == "active"
    assert (
        client.post(
            "/api/training/workspace", headers={"X-POS-Training-Attempt": "different-attempt"}, json={"route": "/pos", "state": {}}
        ).status_code
        == 409
    )
    assert client.post("/api/training/workspace", json={"route": "/pos", "state": {"note": "a" * 50001}}).status_code == 422


def test_reading_case_cannot_change_money_and_inspection_is_specific(training):
    app, client, _ = training
    enrol(client, "cashier")
    attempt = begin(client, "uncertain-payment", "review")
    f = fixture(app, client)
    assert client.post(f"/api/orders/{f['order']}/pay", json={}).status_code == 403
    answer(client, attempt)
    # Authentication/health polling is not evidence of reviewing the assigned record.
    ok(client.get("/api/auth/me"))
    assert ok(client.post("/api/training/check", json={}))["status"] == "active"
    ok(client.get("/api/orders"))
    assert ok(client.post("/api/training/check", json={}))["status"] == "passed"


def test_notes_preserved_without_keyword_scoring_and_limits_fail_clearly(training):
    app, client, _ = training
    enrol(client, "cashier")
    begin(client, "cash-sale")
    note = "Please discuss: I checked twice. — salamat! "
    ok(client.post("/api/training/draft", json={"note": note, "step": 1}))
    assert client.post("/api/training/draft", json={"note": "a" * 2001}).status_code == 422
    assert ok(client.get("/api/training/me"))["attempt"]["note"] == note


def test_free_practice_resets_only_sample_data(training):
    app, client, root = training
    enrol(client, role="cashier")
    lesson = begin(client, "cash-sale")
    ok(client.post("/api/training/draft", json={"note": "Keep this lesson note."}))
    before = ok(client.get("/api/training/report"))
    free = ok(client.post("/api/training/free/open"))
    assert free["route"] == "/pos"
    assert ok(client.post("/api/training/free/open")) == free
    client.headers["X-POS-Training-Attempt"] = free["id"]
    order, = ok(client.get("/api/orders"))
    ok(client.post(f"/api/orders/{order['id']}/pay", json={"payments": [
        {"tender_type": "cash", "amount_applied": order["total_amount"], "amount_received": order["total_amount"]},
    ]}))
    assert ok(client.get("/api/orders"))[0]["status"] == "paid"
    assert client.post("/api/training/check").status_code == 409
    ok(client.post("/api/training/workspace", json={"route": "/pos", "state": {"draft": "sample"}}))

    reset = ok(client.post("/api/training/free/reset"))
    assert reset["id"] != free["id"]
    assert not (root / f"free-{free['id']}.sqlite").exists()
    assert client.get("/api/orders").status_code == 409
    client.headers["X-POS-Training-Attempt"] = reset["id"]
    assert ok(client.get("/api/orders"))[0]["status"] != "paid"
    assert ok(client.get("/api/training/workspace?route=/pos")) == {"state": {}}
    assert ok(client.get("/api/training/report")) == before
    client.headers["X-POS-Training-Attempt"] = lesson["id"]
    assert ok(client.get("/api/training/me"))["attempt"]["note"] == "Keep this lesson note."
    assert fixture(app, client)["order"] == ok(client.get("/api/orders"))[0]["id"]
    assert client.post("/api/training/free/reset").status_code == 409


def test_free_practice_keeps_roles_and_learners_separate(training):
    from fastapi.testclient import TestClient

    app, client, _ = training
    enrol(client, role="cashier", name="Sample cashier")
    other = TestClient(app, headers=dict(client.headers))
    enrol(other, role="kitchen", name="Sample kitchen")
    free = ok(client.post("/api/training/free/open"))
    own = ok(other.post("/api/training/free/open"))
    assert own["route"] == "/kitchen"
    other.headers["X-POS-Training-Attempt"] = free["id"]
    assert other.get("/api/orders").status_code == 409
    other.headers["X-POS-Training-Attempt"] = own["id"]
    assert other.post("/api/orders", json={}).status_code == 403
    client.headers["X-POS-Training-Attempt"] = free["id"]
    assert client.get("/api/integrations").status_code == 403
    assert client.post("/api/catalog/items/1/availability", json={}).status_code == 403
    assert client.post("/api/training/resume", json={"id": free["id"]}).status_code == 404


def test_ticket_review_distinguishes_unavailable_from_empty(training):
    _, client, _ = training
    enrol(client, "kitchen")
    attempt = begin(client, "acknowledge", "review")
    steps = " ".join(attempt["steps"])
    assert "Kitchen, Cafe, Bar" in steps
    assert "Wait while you see “Loading tickets…”" in steps
    assert "“Tickets unavailable”, tap Refresh" in steps
    assert "“No tickets in this view.” means only this view is empty" in steps
    assert "Cafe" in attempt["question"] and "Tickets unavailable" in attempt["question"]
    ok(client.get("/api/kitchen/tickets"))
    for action, status in [("Enter the order again", "active"), ("Assume", "active"), ("Tap Refresh", "passed")]:
        choice = next(c for c in attempt["choices"] if c["text"].startswith(action))
        if status == "passed":
            assert "Tap Start when you begin" in choice["text"]
        ok(client.post("/api/training/draft", json={"answer": choice["id"]}))
        assert ok(client.post("/api/training/check", json={}))["status"] == status


def test_ticket_recipe_uses_fictional_training_card(training):
    app, client, _ = training
    enrol(client, role="kitchen")
    begin(client, "acknowledge", "review")
    row = fixture(app, client)
    response = client.get(f"/api/recipes/ticket/{row['line']}")
    assert response.headers["X-POS-Environment"] == "isolated-training"
    card = ok(response)
    assert card["recipe_version"] == "Fictional practice card"
    assert card["prep_yield"] == "8 practice portions"
    assert ok(client.get("/api/recipes/ticket/999999")) == {"availability": "unlinked"}


def test_candidate_verified_booking_and_dashboard_read(training):
    app, client, _ = training
    enrol(client, "cashier", name="Candidate cashier")
    assert client.post("/api/training/start", json={"lesson":"daily-indicators","mode":"review"}).status_code == 403
    attempt = begin(client,"room-charge")
    f = fixture(app,client)
    # Candidate API now rechecks selected current booking, not just the picker.
    p=dict(tender_type="room_charge",amount_applied=f["total"],room_charge_room_number=f["room"],
           room_charge_guest_label="Wrong Guest",room_charge_booking_snapshot_id=1,
           room_charge_booking_date=f["date"],room_charge_service_date=f["date"],room_charge_service_type="room_service")
    res=client.post(f"/api/orders/{f['order']}/pay",json={"payments":[p]})
    assert res.status_code==400,res.text
    solve(app,client,attempt)
    enrol(client,"manager",name="Candidate supervisor")
    attempt=begin(client,"daily-indicators","review")
    answer(client,attempt)
    assert ok(client.post("/api/training/check",json={}))["status"]=="active"
    overview=ok(client.get("/api/dashboard/summary"))
    assert overview["z_report"]["order_count"]==1
    solve(app,client,attempt)


def test_candidate_kitchen_recall_in_actual_training_sample(training):
    app,client,_=training
    enrol(client,"kitchen",name="Candidate cook")
    attempt=begin(client,"serve")
    f=fixture(app,client)
    path=f"/api/kitchen/lines/{f['line']}/status"
    ok(client.post(path,json={"kitchen_status":"in_progress"}))
    ok(client.post(path,json={"kitchen_status":"ready"}))
    recalled=ok(client.post(path,json={"kitchen_status":"in_progress"}))
    assert recalled["ready_quantity"]==0 and recalled["item_readiness"]=="not_ready"
    ok(client.post(path,json={"kitchen_status":"ready"}))
    ok(client.post(path,json={"kitchen_status":"served"}))
    assert client.post(path,json={"kitchen_status":"ready"}).status_code==400
    answer(client,attempt)
    assert ok(client.post("/api/training/check",json={}))["status"]=="passed"


def test_room_charge_lessons_preserve_select_only_and_pending_handoff():
    charge, mismatch, pending = (BY_ID[key] for key in ("room-charge", "wrong-guest", "folio-status"))
    for lesson in (charge, mismatch, pending):
        assert lesson["module"] == "D"
        assert "cashier" in lesson["roles"]
        assert "kitchen" not in lesson["roles"]
    assert (charge["route"], charge["kind"]) == ("/pos", "room")
    steps = " ".join(charge["steps"])
    assert steps.index("Check the booking confirmation") < steps.index("Finalize / Send to Folio")
    assert "verified bookings only" in charge["problem"]
    assert "pending folio" in steps
    assert "does not add cash" in charge["rule"]
    for lesson in (mismatch, pending):
        assert (lesson["route"], lesson["kind"]) == ("/room-charges", "read")
    assert "Stop and ask Reception" in mismatch["correct"]
    assert "original order number" in pending["problem"]
    assert "current posting status" in pending["correct"]
    assert "actual receipt/date" in pending["problem"]
    assert "A new room charge for the same amount." in pending["wrong"]


def test_modifier_evidence_keeps_original_order_and_sync_lesson_rules():
    modifier, edit, held, sync = (BY_ID[key] for key in (
        "modifiers", "edit-order", "hold-order", "sync-review",
    ))
    assert "cashier" in modifier["roles"]
    assert (modifier["route"], modifier["kind"]) == ("/pos", "modifier")
    assert "Choose Extra cheese" in " ".join(modifier["steps"])
    assert "price and kitchen instruction stay together" in modifier["rule"]
    assert "keep that line intact" in edit["rule"]
    assert "order number has not changed" in " ".join(held["steps"])
    assert "sale and delivery to another application are separate facts" in sync["rule"]
    assert "Do not create another sale" in sync["problem"]
    assert "existing event and destination" in sync["correct"]
