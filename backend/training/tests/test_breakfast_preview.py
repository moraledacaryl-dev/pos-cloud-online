"""Owner-preview-only practice uses real local POS records; no external gateway."""

import uuid
from decimal import Decimal

from fastapi.testclient import TestClient

from training.curriculum import BREAKFAST_PREVIEW_LESSONS, LESSONS, VERSION
from training.main import create_app

OWNER_TEST_REVISION = "owner-test-no-approved-media"
HEADERS = {"X-Requested-With": "HiddenOasisPOSTraining", "Origin": "http://127.0.0.1:3430"}


def ok(response):
    assert response.status_code < 300, response.text
    return response.json()


def client_for(tmp_path, monkeypatch, preview):
    import os
    for key in list(os.environ):
        if key in {"DATABASE_URL", "SECRET_KEY", "ENVIRONMENT", "REDIS_URL", "NEXT_PUBLIC_API_BASE"} or key.startswith(
            ("ACCOUNTING_", "INVENTORY_", "OPERATIONS_", "STAFF_", "PGHOST", "PGDATABASE", "PGUSER", "PGPASSWORD")
        ) or "INTEGRATION" in key:
            monkeypatch.delenv(key, raising=False)
    app = create_app(tmp_path / "pos-training", guard_network=False, breakfast_preview=preview)
    return app, TestClient(app, headers=HEADERS)


def enroll(client, role):
    ok(client.post("/api/training/enrol", json={"name": "Breakfast fixture " + role, "role": role, "pin": "Practice-123"}))


def start(app, client, lesson, mode="guided"):
    learner = app.state.store.identify(client.cookies["pos_training_person"])
    key = (app.state.store.root / "trainer-key").read_text().strip()
    ok(client.post("/api/training/breakfast-preview/unlock", json={"learner": learner["id"], "lesson": lesson, "revision":OWNER_TEST_REVISION},
                   headers={"X-Training-Trainer": key}))
    attempt = ok(client.post("/api/training/start", json={"lesson": lesson, "mode": mode}))
    client.headers["X-POS-Training-Attempt"] = attempt["id"]
    learner = app.state.store.identify(client.cookies["pos_training_person"])
    active = app.state.store.attempt(learner)
    return attempt, active["fixture"]


def answer(client, attempt, question_answer):
    choice = next(x["id"] for x in attempt["choices"] if x["text"] == question_answer)
    ok(client.post("/api/training/draft", json={"answer": choice, "note": "Owner preview only"}))
    return ok(client.post("/api/training/check", json={}))


def test_preview_default_closed_and_original_ids_unchanged(training):
    _, client, _ = training
    data = ok(client.get("/api/training/catalogue"))
    assert len(LESSONS) == len(data["lessons"]) == 45
    assert data["version"] == VERSION
    assert data["breakfast_owner_preview"] is False
    assert not {row["id"] for row in BREAKFAST_PREVIEW_LESSONS}.intersection(row["id"] for row in data["lessons"])
    enroll(client, "cashier")
    assert client.post("/api/training/start", json={"lesson": "BF-CASHIER-01", "mode": "guided"}).status_code == 403


def cash_payload(f, *, rid=None, only=False, price="225.00"):
    choices = [{"guest_slot": 1, "charge_kind": "included", "catalog_item_id": f["breakfast_meal"], "note": "No butter"}]
    if not only:
        choices.append({"guest_slot": 3, "charge_kind": "additional", "catalog_item_id": f["breakfast_meal"], "note": "No syrup",
                        "modifiers": [{"id": "upgrade", "labels": ["Extra egg"]}]})
    return {"client_request_id": rid or str(uuid.uuid4()), "register_session_id": f["session"], "booking_id": f["breakfast_booking"],
            "service_date": f["date"], "expected_additional_price": price, "choices": choices,
            "extras": [] if only else [{"catalog_item_id": f["breakfast_extra"], "quantity": 1}]}


def test_cashier_owner_preview_partial_extra_retry_payment_and_assessment(tmp_path, monkeypatch):
    app, client = client_for(tmp_path, monkeypatch, True)
    enroll(client, "cashier")
    assert client.post("/api/training/start", json={"lesson":"BF-CASHIER-01","mode":"guided"}).status_code == 409
    assert client.post("/api/training/breakfast-preview/unlock", json={"learner":"none","lesson":"BF-CASHIER-01","revision":OWNER_TEST_REVISION}).status_code == 403
    attempt, f = start(app, client, "BF-CASHIER-01")
    assert len(ok(client.get("/api/training/catalogue"))["lessons"]) == 47
    available = ok(client.get("/api/breakfast/choices"))
    assert available["allowances"][0]["available_included_slots"] == [1, 2]
    invalid = cash_payload(f, price="200.00")
    assert client.post("/api/breakfast/orders", json=invalid).status_code == 409
    assert ok(client.get("/api/breakfast/choices"))["allowances"][0]["available_included_slots"] == [1, 2]
    payload = cash_payload(f)
    order = ok(client.post("/api/breakfast/orders", json=payload))
    assert Decimal(str(order["total_amount"])) == Decimal("340")
    assert ok(client.post("/api/breakfast/orders", json=payload))["id"] == order["id"]
    assert client.post("/api/breakfast/orders", json=cash_payload(f)).status_code == 400
    assert ok(client.get("/api/breakfast/choices"))["allowances"][0]["available_included_slots"] == [2]
    result = ok(client.post(f"/api/orders/{order['id']}/pay", json={"payments": [
        {"tender_type": "cash", "amount_applied": 340, "amount_received": 340, "accounting_financial_account_id": 1}]}))
    assert result["status"] == "paid"
    checked = answer(client, attempt, "Use only that guest's slot and leave the other available.")
    assert checked["status"] == "passed", checked["result"]
    _, new = start(app, client, "BF-CASHIER-01")
    assert new["actor"] != f["actor"]  # Pending browser state cannot cross attempts.
    assert ok(client.get("/api/breakfast/choices"))["allowances"][0]["available_included_slots"] == [1, 2]
    included = ok(client.post("/api/breakfast/orders", json=cash_payload(new, only=True)))
    assert included["status"] == "paid" and Decimal(str(included["total_amount"])) == 0
    assert ok(client.get("/api/breakfast/choices"))["allowances"][0]["available_included_slots"] == [2]


def test_kitchen_owner_preview_station_notes_and_handoff(tmp_path, monkeypatch):
    app, client = client_for(tmp_path, monkeypatch, True)
    enroll(client, "kitchen")
    attempt, f = start(app, client, "BF-KITCHEN-01")
    tickets = ok(client.get("/api/kitchen/tickets"))
    assert any(row["is_room_breakfast"] and row["guest_name"] is None and "Guest 1" in row["note"] for row in tickets)
    assert client.get("/api/breakfast/choices").status_code == 403
    for status in ("in_progress", "ready", "served"):
        ok(client.post(f"/api/kitchen/lines/{f['breakfast_lines'][0]}/status", json={"kitchen_status": status}))
    result = answer(client, attempt, "No, only Guest 2.")
    assert result["status"] == "passed", result["result"]

def test_approved_video_question_gate_then_trainer_unlock(tmp_path, monkeypatch):
    from test_prelesson import publish
    app, client = client_for(tmp_path, monkeypatch, True)
    enroll(client, "cashier")
    root = app.state.store.root
    revision = publish(root, lesson="cashier:BF-CASHIER-01")
    learner = app.state.store.identify(client.cookies["pos_training_person"])
    trainer_headers = {"X-Training-Trainer": (root / "trainer-key").read_text().strip()}
    payload = {"learner": learner["id"], "lesson": "BF-CASHIER-01", "revision":revision}
    assert client.post("/api/training/breakfast-preview/unlock", json=payload, headers=trainer_headers).status_code == 409
    path = "/api/training/prelesson/BF-CASHIER-01"
    ack = ok(client.post(path + "/acknowledge", json={"revision": revision}))
    texts = ["Use only that guest's slot and leave the other available.", "Review and use the current confirmed amount."]
    answers = {q["id"]: next(c["id"] for c in q["choices"] if c["text"] == text) for q, text in zip(ack["questions"], texts)}
    assert ok(client.post(path + "/check", json={"revision":revision,"answers":answers}))["passed"]
    assert client.post("/api/training/start", json={"lesson":"BF-CASHIER-01","mode":"independent"}).status_code == 409
    ok(client.post("/api/training/breakfast-preview/unlock", json=payload, headers=trainer_headers))
    attempt = ok(client.post("/api/training/start", json={"lesson":"BF-CASHIER-01","mode":"independent"}))
    assert attempt["prelesson"] and not attempt["steps"] and not attempt["choices"]


def test_cafe_preview_handles_own_add_on_not_guest_meals(tmp_path, monkeypatch):
    app, client = client_for(tmp_path, monkeypatch, True)
    enroll(client, "cafe")
    attempt, f = start(app, client, "BF-KITCHEN-01")
    assert "Cafe station" in attempt["task"]
    for status in ("in_progress", "ready", "served"):
        ok(client.post(f"/api/kitchen/lines/{f['breakfast_lines'][3]}/status", json={"kitchen_status": status}))
    assert answer(client, attempt, "No, only Guest 2.")["status"] == "passed"


def test_cashier_preview_same_room_charge_not_cash(tmp_path, monkeypatch):
    app, client = client_for(tmp_path, monkeypatch, True)
    enroll(client, "cashier")
    attempt, f = start(app, client, "BF-CASHIER-01")
    order = ok(client.post("/api/breakfast/orders", json=cash_payload(f)))
    pay = f"/api/orders/{order['id']}/pay"
    invalid = {"tender_type": "room_charge", "amount_applied": 340,
               "room_charge_booking_snapshot_id": 999999, "room_charge_service_type": "signed_from_cafe",
               "room_charge_service_date": f["date"]}
    assert client.post(pay, json={"payments":[invalid]}).status_code >= 400
    valid = {**invalid, "room_charge_booking_snapshot_id": f["breakfast_folio"]}
    result = ok(client.post(pay, json={"payments":[valid]}))
    assert result["status"] == "folio_pending"
    from sqlalchemy.orm import Session

    from app.models.entities import PosOrderPayment
    from training.scenarios import engine_for
    engine = engine_for(app.state.store.root / ("attempt-" + attempt["id"] + ".sqlite"))
    try:
        with Session(engine) as db:
            payments = db.query(PosOrderPayment).filter_by(order_id=order["id"]).all()
            assert len(payments) == 1 and not payments[0].is_cash and payments[0].tender_type == "room_charge"
    finally:
        engine.dispose()
    assert answer(client, attempt, "Use only that guest's slot and leave the other available.")["status"] == "passed"


def test_exact_media_revision_unlock_rejects_prior_test_and_stale_replay(tmp_path, monkeypatch):
    import json

    from test_prelesson import publish
    app, client = client_for(tmp_path, monkeypatch, True)
    enroll(client, "cashier")
    root = app.state.store.root
    learner = app.state.store.identify(client.cookies["pos_training_person"])
    headers = {"X-Training-Trainer": (root / "trainer-key").read_text().strip()}
    lesson = "BF-CASHIER-01"
    unlock = "/api/training/breakfast-preview/unlock"
    path = "/api/training/prelesson/" + lesson
    def payload(rev):return {"learner":learner["id"],"lesson":lesson,"revision":rev}
    def state():return next(r for r in ok(client.get("/api/training/me"))["breakfast_preview"] if r["lesson"]==lesson)
    def quiz(revision):
        ack=ok(client.post(path+"/acknowledge",json={"revision":revision}))
        texts=["Use only that guest's slot and leave the other available.","Review and use the current confirmed amount."]
        answers={q["id"]:next(c["id"] for c in q["choices"] if c["text"]==t) for q,t in zip(ack["questions"],texts)}
        assert ok(client.post(path+"/check",json={"revision":revision,"answers":answers}))["passed"]
    # Explicit owner TEST mode can open fictional practice with no approved media.
    old,_=start(app,client,lesson)
    assert state()["revision"]==OWNER_TEST_REVISION and state()["unlocked"]
    rev1=publish(root,lesson="cashier:"+lesson,content=b"synthetic-reviewed-revision-1")
    assert state()["revision"]==rev1 and not state()["unlocked"]
    assert client.get("/api/breakfast/choices").status_code==409
    assert client.post("/api/training/resume",json={"id":old["id"]}).status_code==409
    assert client.post(unlock,json=payload(OWNER_TEST_REVISION),headers=headers).status_code==409
    assert client.post(unlock,json=payload(rev1),headers=headers).status_code==409
    quiz(rev1)
    assert client.post("/api/training/start",json={"lesson":lesson,"mode":"independent"}).status_code==409
    assert client.post(unlock,json=payload(rev1)).status_code==403
    ok(client.post(unlock,json=payload(rev1),headers=headers))
    first=ok(client.post("/api/training/start",json={"lesson":lesson,"mode":"independent"}));client.headers["X-POS-Training-Attempt"]=first["id"]
    assert first["prelesson"] and state()["unlocked"]
    rev2=publish(root,lesson="cashier:"+lesson,content=b"synthetic-reviewed-revision-2")
    assert state()["revision"]==rev2 and not state()["unlocked"]
    assert client.get("/api/training/video/"+lesson,params={"rev":rev1}).status_code==409
    assert client.post(path+"/acknowledge",json={"revision":rev1}).status_code==409
    assert client.post(unlock,json=payload(rev1),headers=headers).status_code==409
    quiz(rev2)
    assert client.post("/api/training/start",json={"lesson":lesson,"mode":"independent"}).status_code==409
    ok(client.post(unlock,json=payload(rev2),headers=headers))
    # Even with fresh permission the old active attempt cannot be resumed/replayed.
    assert client.post("/api/training/resume",json={"id":first["id"]}).status_code==409
    assert client.get("/api/breakfast/choices").status_code==409
    second=ok(client.post("/api/training/start",json={"lesson":lesson,"mode":"independent"}));client.headers["X-POS-Training-Attempt"]=second["id"]
    assert second["id"]!=first["id"] and second["prelesson"]
    # Current declared approval with changed bytes must fail closed, never fall
    # through to the no-media TEST bypass, even with the trainer key.
    (root/"approved-media"/"demo.mp4").write_bytes(b"corrupt-unapproved-replacement")
    assert state()["media_unavailable"] and not state()["unlocked"]
    assert client.post(unlock,json=payload(OWNER_TEST_REVISION),headers=headers).status_code==409
    assert client.get("/api/breakfast/choices").status_code==409
    manifest=root/"approved-media"/"manifest.json";pending=json.loads(manifest.read_text());pending["cashier:"+lesson]["approved"]=False;manifest.write_text(json.dumps(pending))
    assert state()["revision"]==OWNER_TEST_REVISION and not state()["unlocked"]
    ok(client.post(unlock,json=payload(OWNER_TEST_REVISION),headers=headers))
    assert client.post("/api/training/resume",json={"id":second["id"]}).status_code==409
    test=ok(client.post("/api/training/start",json={"lesson":lesson,"mode":"guided"}))
    assert not test["prelesson"]
    history=app.state.store.history(learner["id"])
    assert {old["id"],first["id"],second["id"],test["id"]} <= {h["id"] for h in history}


def test_pre_revision_unlock_migration_preserves_old_history_but_grants_nothing(tmp_path, monkeypatch):
    from training.store import Store
    app, client=client_for(tmp_path,monkeypatch,True)
    enroll(client,"cashier")
    old,_=start(app,client,"BF-CASHIER-01")
    root=app.state.store.root
    learner=app.state.store.identify(client.cookies["pos_training_person"])
    # Recreate the old local progress schema exactly in this disposable DB.
    with app.state.store.connect() as db:
        db.execute("ALTER TABLE breakfast_preview_unlocks DROP COLUMN media_revision")
    previous=app.state.store.one("SELECT * FROM breakfast_preview_unlocks WHERE learner_id=?",(learner["id"],))
    migrated=Store(root)
    row=migrated.one("SELECT * FROM breakfast_preview_unlocks WHERE learner_id=?",(learner["id"],))
    assert {k:v for k,v in row.items() if k!='media_revision'}==previous and row['media_revision'] is None
    assert client.post("/api/training/start",json={"lesson":"BF-CASHIER-01","mode":"guided"}).status_code==409
    assert client.post("/api/training/resume",json={"id":old["id"]}).status_code==409
    assert old["id"] in {h["id"] for h in migrated.history(learner["id"])}
