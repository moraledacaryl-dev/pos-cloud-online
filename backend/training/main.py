"""Independent training entry point, participant databases and assessment boundary."""

import asyncio
import hashlib
import json
import os
import random
import secrets
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from training.companions import REFERENCE, approved_companions
from training.curriculum import BREAKFAST_PREVIEW_LESSONS, BY_ID, LESSONS, MODULES, ROLES, SOURCE, VERSION, for_role
from training.media import MediaCatalogue
from training.role_group import allowed_roles, role_group
from training.safety import configure, install_network_guard
from training.store import Store, hash_pin, valid_pin

COOKIE = "pos_training_person"
ATTEMPT_COOKIE = "pos_training_attempt"
ORIGINS = {"http://127.0.0.1:3430", "http://localhost:3430"}
ACCOUNTS = [
    dict(id=1, name="Practice Café Drawer", code="PRACTICE-CASH", account_type="cash"),
    dict(id=2, name="Practice GCash", code="PRACTICE-GCASH", account_type="gcash"),
    dict(id=3, name="Practice Safe", code="PRACTICE-SAFE", account_type="safe"),
]


def create_app(root: Path, guard_network=True, breakfast_preview=None):
    root = configure(root)
    if guard_network:
        install_network_guard()
    from app.api import api_router
    from app.api.deps import get_current_user, require_permissions
    from app.db.database import get_db
    from app.models.entities import PosOrderLine, User
    from training.scenarios import engine_for, prepare, values, verify

    store = Store(root)
    startup_roles = allowed_roles(root, ROLES)
    def current_roles():
        return startup_roles & allowed_roles(root, ROLES)
    preview_enabled = role_group(root) is None and (os.environ.get("POS_TRAINING_BREAKFAST_PREVIEW") == "1" if breakfast_preview is None else bool(breakfast_preview))
    preview_ids = {row["id"] for row in BREAKFAST_PREVIEW_LESSONS}
    # A separate sentinel can authorize only explicit owner TEST mode; it can
    # never compare equal to an approved MP4's 64-character SHA-256 revision.
    owner_test_revision = "owner-test-no-approved-media"
    course_lessons = LESSONS + (BREAKFAST_PREVIEW_LESSONS if preview_enabled else [])
    course_by_id = {**BY_ID, **{row["id"]: row for row in BREAKFAST_PREVIEW_LESSONS}}
    media = MediaCatalogue(root, {row["id"]: row for row in course_lessons})
    app = FastAPI(title="Hidden Oasis POS Training", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store

    def identity(request):
        learner = store.identify(request.cookies.get(COOKIE, ""))
        if not learner:
            raise HTTPException(401, "Return to Training and sign in to your practice profile.")
        if learner["role"] not in current_roles():
            raise HTTPException(403, "Use a practice profile for this training package.")
        return learner

    def attempt_for(request, write=False, selected=None, lesson_only=False):
        learner = identity(request)
        supplied = selected or request.headers.get("x-pos-training-attempt")
        free = store.free(learner["id"]) if supplied and not lesson_only else None
        if free and free["version"] == VERSION and supplied == free["id"]:
            return learner, free
        attempt = store.attempt(learner)
        if attempt and attempt["lesson"] in preview_ids:
            if not preview_enabled:
                raise HTTPException(403, "Breakfast practice is owner preview only.")
            if not preview_attempt_current(learner, attempt):
                raise HTTPException(409, "Breakfast video or permission changed. Start a fresh owner-preview practice after the current video and trainer check.")
        if not attempt or attempt["version"] != VERSION:
            raise HTTPException(409, "Choose a current lesson from your course.")
        if (write or supplied) and supplied != attempt["id"]:
            raise HTTPException(409, "This practice changed in another tab. Return to your course to continue.")
        return learner, attempt

    def practice_path(attempt):
        prefix = "free-" if attempt["mode"] == "free" else "attempt-"
        return root / (prefix + attempt["id"] + ".sqlite")

    def sandbox(request: Request):
        _, attempt = attempt_for(request)
        path = practice_path(attempt)
        if path.is_symlink() or not path.is_file():
            raise HTTPException(409, "The practice file is unavailable. Keep your history and ask your trainer for help.")
        engine = engine_for(path)
        try:
            with Session(engine) as db:
                yield db
        finally:
            engine.dispose()

    def actor(request: Request, db: Session = Depends(get_db)):
        _, attempt = attempt_for(request)
        user = db.get(User, attempt["fixture"]["actor"])
        if not user:
            raise HTTPException(409, "This practice account is unavailable. Ask your trainer for help.")
        return user

    app.dependency_overrides[get_db] = sandbox
    app.dependency_overrides[get_current_user] = actor

    def set_identity(response, learner_id):
        response.set_cookie(COOKIE, store.token(learner_id), httponly=True, samesite="strict", max_age=180 * 86400)

    def public_attempt(attempt):
        if not attempt or attempt["lesson"] in preview_ids and not preview_enabled:
            return None
        learner = store.learner(attempt["learner_id"])
        if attempt["lesson"] in preview_ids and not preview_attempt_current(learner, attempt):
            return None
        lesson = for_role(course_by_id[attempt["lesson"]], learner["role"])
        fixture = attempt["fixture"]
        prelesson = bool(attempt.get("prelesson_revision"))
        rng = random.Random(attempt["id"])
        choices = [lesson["correct"], *lesson["wrong"]]
        rng.shuffle(choices)

        def choice_key(text):
            return hashlib.sha256((attempt["id"] + text).encode()).hexdigest()[:24]

        return dict(
            id=attempt["id"],
            lesson=lesson["id"],
            title=lesson["title"],
            module=lesson["module"],
            kind=lesson["kind"],
            mode=attempt["mode"],
            prelesson=prelesson,
            status=attempt["status"],
            step=attempt["step"],
            hints=attempt["hints"],
            note=attempt["note"],
            answer=attempt["answer"],
            task=lesson["task"].format(**fixture),
            route=lesson["route"],
            steps=[s.format(**fixture) for s in lesson["steps"]] if (not prelesson and attempt["mode"] in {"guided", "review"}) or attempt["hints"] else [],
            rule=lesson["rule"] if not prelesson or attempt["hints"] or attempt["status"] != "active" else "",
            problem=lesson["problem"] if not prelesson and (attempt["mode"] != "independent" or attempt["hints"]) or prelesson and attempt["hints"] else "",
            question="" if prelesson else lesson["question"],
            choices=[] if prelesson else [dict(id=choice_key(s), text=s) for s in choices],
            result=attempt["result"],
        )

    def preview_revision(learner, lesson, entry):
        if not preview_enabled or learner["role"] not in lesson["roles"]:
            return None
        if entry:
            return entry["revision"]
        if media.approval_declared_or_invalid(learner["role"], lesson["id"]):
            return None  # An unusable approval must never fall through to owner TEST.
        return owner_test_revision

    def preview_unlocked(learner, lesson, revision):
        if not revision:
            return False
        row = store.one("SELECT media_revision FROM breakfast_preview_unlocks WHERE learner_id=? AND lesson=? AND version=?",
                        (learner["id"], lesson["id"], VERSION))
        return bool(row and row["media_revision"] == revision)

    def preview_attempt_current(learner, attempt):
        lesson = course_by_id[attempt["lesson"]]
        entry = media.entries(learner["role"], only_lesson=lesson["id"]).get(lesson["id"])
        revision = preview_revision(learner, lesson, entry)
        if not revision or not preview_unlocked(learner, lesson, revision):
            return False
        if entry:
            return (attempt.get("prelesson_revision") == revision
                    and bool(prelesson_state(learner, lesson, entry)["passed"]))
        return revision == owner_test_revision and not attempt.get("prelesson_revision")

    def preview_status(learner):
        if not preview_enabled:
            return []
        entries = media.entries(learner["role"])
        result = []
        for row in BREAKFAST_PREVIEW_LESSONS:
            if learner["role"] not in row["roles"]:
                continue
            entry = entries.get(row["id"])
            revision = preview_revision(learner, row, entry)
            result.append({"lesson": row["id"], "title": row["title"], "revision": revision,
                           "unlocked": preview_unlocked(learner, row, revision),
                           "media_approved": bool(entry), "media_unavailable": revision is None,
                           "prelesson_passed": bool(prelesson_state(learner, row, entry)["passed"]) if entry else False})
        return result

    def report(learner):
        history = store.history(learner["id"])
        assigned = [row for row in course_lessons if learner["role"] in row["roles"]]
        passed = {
            h["lesson"]
            for h in history
            if h["version"] == VERSION
            and h["status"] == "passed"
            and h["lesson"] in {row["id"] for row in assigned}
            and ((h["mode"] == "independent" and h["hints"] == 0) or (h["mode"] == "review" and course_by_id[h["lesson"]]["kind"] == "read"))
        }
        complete = all(row["id"] in passed for row in assigned)
        reviews = store.all(
            "SELECT decision,note,reviewer,created_at FROM reviews WHERE learner_id=? AND version=? ORDER BY id DESC",
            (learner["id"], VERSION),
        )
        return dict(
            learner=learner,
            breakfast_preview=preview_status(learner),
            history=history,
            completed=sorted(passed),
            total=len(assigned),
            course_complete=complete,
            reviews=reviews,
            status="Trainer signed off"
            if complete and reviews and reviews[0]["decision"] == "approved"
            else "Ready for trainer review"
            if complete
            else "In progress",
            version=VERSION,
        )

    @app.middleware("http")
    async def boundary(request, call_next):
        path = request.url.path
        method = request.method

        def reject(code, detail):
            return JSONResponse(status_code=code, content={"detail": detail}, headers={"Cache-Control": "no-store"})

        if request.headers.get("host", "").split(":")[0] not in {"127.0.0.1", "localhost", "testserver"}:
            return reject(403, "Open the local POS Training window.")
        if method not in {"GET", "HEAD", "OPTIONS"}:
            if request.headers.get("origin") not in ORIGINS | {None} or request.headers.get("x-requested-with") != "HiddenOasisPOSTraining":
                return reject(403, "Save practice work from the POS Training window.")
        is_business = path.startswith("/api/") and not path.startswith("/api/training/") and not (path == "/api/kitchen/stream" and method == "GET")
        if is_business:
            try:
                learner, attempt = attempt_for(request, method not in {"GET", "HEAD"})
            except HTTPException as exc:
                return reject(exc.status_code, exc.detail)
            # Source identity/login, live delivery, imports and setup are not employee practice actions.
            blocked = (
                "/api/integrations",
                "/api/seed",
                "/api/auth/login",
                "/api/auth/bootstrap",
                "/api/auth/refresh",
                "/api/auth/change-password",
                "/api/auth/users",
                "/api/registers/accounting-accounts/",
                "/api/sync/run",
                "/api/sync/retry",
                "/api/sync/room-charge-bookings",
                "/api/recipes/upload",
            )
            if path.startswith(blocked):
                return reject(403, "This action belongs to the live setup or delivery process. Return to your assigned task.")
            if method not in {"GET", "HEAD"}:
                if attempt["status"] != "active" and path != "/api/kitchen/stream-ticket":
                    return reject(409, "This attempt is preserved. Start a new practice to make further changes.")
                from training.policy import allowed_change, allowed_free_change

                permitted = (
                    allowed_free_change(path, method, learner["role"]) if attempt["mode"] == "free"
                    else allowed_change(path, method, course_by_id[attempt["lesson"]], attempt["fixture"])
                )
                if not permitted:
                    return reject(403, "This change is outside the current practice. Your saved work was kept.")
        try:
            response = await call_next(request)
        except HTTPException as exc:
            response = reject(exc.status_code, exc.detail)
        if is_business and attempt["mode"] != "free":
            store.execute(
                "INSERT INTO events(attempt,path,method,status) VALUES (?,?,?,?)", (attempt["id"], path, method, response.status_code)
            )
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-POS-Environment"] = "isolated-training"
        return response

    class Enrol(BaseModel):
        name: str = Field(min_length=1, max_length=60)
        role: str
        pin: str = Field(min_length=6, max_length=64)

    class SignIn(BaseModel):
        name: str = Field(min_length=1, max_length=60)
        pin: str = Field(min_length=6, max_length=64)

    @app.get("/api/training/catalogue")
    def catalogue():
        roles = current_roles()
        public = [{**{k: v for k, v in row.items() if k not in {"correct", "wrong", "steps", "task"}},
                   "roles": [role for role in row["roles"] if role in roles]}
                  for row in course_lessons if roles.intersection(row["roles"])]
        return dict(
            environment="isolated-training",
            instance=os.environ.get("POS_TRAINING_LAUNCH_NONCE", ""),
            version=VERSION,
            roles={role: label for role, label in ROLES.items() if role in roles},
            modules=MODULES,
            lessons=public,
            source=SOURCE,
            breakfast_owner_preview=preview_enabled,
        )


    # A clip is only available after packaging an explicit, hash-verified local
    # approval manifest. The viewing acknowledgment is self-reported, not telemetry.
    def media_lesson(request, lesson_id):
        learner = identity(request)
        lesson = course_by_id.get(lesson_id)
        if not lesson or learner["role"] not in lesson["roles"] or lesson["id"] in preview_ids and not preview_enabled:
            raise HTTPException(403, "Choose a lesson assigned to your duty.")
        entry = media.entries(learner["role"]).get(lesson_id)
        if not entry:
            raise HTTPException(404, "This lesson video has not been published.")
        return learner, for_role(lesson, learner["role"]), entry

    def prelesson_state(learner, lesson, entry):
        return store.one(
            "SELECT acknowledged,passed FROM prelessons WHERE learner_id=? AND lesson=? AND version=? AND revision=?",
            (learner["id"], lesson["id"], VERSION, entry["revision"]),
        ) or {"acknowledged": 0, "passed": 0}

    # Existing curriculum decision check plus a distinct transfer/safety scenario.
    module_scenarios = {
        "A": ("The POS header shows the wrong drawer or a previous cashier’s session. What should you do?", "Ask the lead to verify the correct drawer and session before recording sales.", ["Use whichever session is open.", "Enter a second session to avoid checking."]),
        "B": ("The guest changes the order after you have saved it. What is the safe first action?", "Open and verify the existing order and coordinate any affected kitchen items.", ["Create a second order for all the same items.", "Ignore the change until payment."]),
        "C": ("Payment confirmation disappears during a connection problem. What comes first?", "Verify the original payment/order status before accepting or retrying payment.", ["Charge the guest again immediately.", "Treat a blank screen as a confirmed payment."]),
        "D": ("A room or guest cannot be verified. What should you do?", "Stop the room charge and ask the responsible lead to verify the correct folio.", ["Charge any room with a similar name.", "Enter an invented room number."]),
        "E": ("A ticket ingredient is unclear. What is the safest action?", "Check the approved recipe and confirm the concern with the lead before service.", ["Guess from a similar dish.", "Mark it served to clear the queue."]),
        "F": ("The transaction has already been paid. What is the safe correction process?", "Have the authorized supervisor verify the original transaction and approved correction.", ["Delete the original record.", "Record an unrelated new sale."]),
        "G": ("The drawer amount differs from the expected amount. What is the right response?", "Record the actual verified amount and report the discrepancy.", ["Adjust the amount to match the expected balance.", "Leave the discrepancy for the next shift."]),
        "H": ("An unresolved order or payment remains at the end of the shift. What comes first?", "Identify the original record and report it during the verified handover.", ["Delete the order to make closing easier.", "Collect it again before looking it up."]),
        "I": ("A save response times out. What should you do before trying again?", "Check the original transaction and avoid entering a duplicate.", ["Create a new transaction immediately.", "Assume every timeout means nothing was saved."]),
        "J": ("You find a task you have not been authorized to perform. What is the correct action?", "Ask your supervisor before making the change.", ["Borrow a colleague's password.", "Complete it without recording the reason."]),
    }

    def prelesson_questions(lesson, learner, entry):
        follow_up = module_scenarios[lesson["module"]]
        if lesson["id"] == "BF-CASHIER-01":
            follow_up = ("The displayed extra breakfast fee changed. Which amount do you use?",
                         "Review and use the current confirmed amount.", ["Always use yesterday's fee.", "Type any amount."])
        elif lesson["id"] == "BF-KITCHEN-01":
            follow_up = ("When do you tap Served?", "After handing off the completed assigned item.",
                         ["When you first start cooking.", "For all meals when one is ready."])
        scenarios = [(lesson["question"], lesson["correct"], lesson["wrong"]), follow_up]
        # Avoid repeating an identical question. Answers stay on the server; IDs
        # are unpredictable per learner/revision, not a correctness indicator.
        if lesson["id"] == "daily-indicators":
            scenarios[1] = ("Which refunds are subtracted from Net sales · today’s orders?", "Refunds recorded on today’s settled orders.", ["All refunds ever recorded.", "Any refund from an older order that was processed today."])
        elif lesson["id"] in {"partial-ready","serve","kitchen-final"}:
            scenarios[1] = ("A dish marked Ready needs more work. What do you select?", "Recall, check the dish again, then mark Ready once finished.", ["Served, so the cook can start again.", "Ready again without checking."])
        elif lesson["id"] in {"room-charge","wrong-guest","folio-status"}:
            scenarios[1] = ("The cashier cannot find a current verified guest. What happens?", "Stop and ask assigned Reception or the supervisor to verify the booking.", ["Make up guest details and send the charge.", "Choose an old booking in the same room."])
        elif lesson["id"] == "acknowledge":
            scenarios[1] = ("Do the Bar and Expo station filters set account permissions?", "No. They filter tickets; the owner sets access.", ["Yes. Selecting Bar disables the register.", "Yes. Selecting Expo creates a new staff role."])
        items = []
        for index, (question, correct, wrong) in enumerate(scenarios):
            salt = learner["id"] + entry["revision"] + lesson["id"] + str(index)
            def key(value):
                return hashlib.sha256((salt + value).encode()).hexdigest()[:32]
            choices = [correct, *wrong]
            random.Random(salt).shuffle(choices)
            items.append(({"id": str(index), "question": question, "choices": [{"id": key(c), "text": c} for c in choices]}, key(correct)))
        return items

    @app.get("/api/training/videos")
    def videos(request: Request):
        learner = identity(request)
        available = media.entries(learner["role"])
        return {"videos": [
            {"lesson": row["id"], "title": row["title"], "module": row["module"],
             "published": row["id"] in available,
             "revision": available[row["id"]]["revision"] if row["id"] in available else None}
            for row in course_lessons if learner["role"] in row["roles"]
        ] + [
            {"lesson": key, "title": row["title"], "module": "Extra", "published": True,
             "revision": row["sha256"], "reference": True, "note": row["note"]}
            for key, row in approved_companions(root, learner["role"]).items()
        ]}

    @app.get("/api/training/companion/{clip_id}")
    def companion(clip_id: str, request: Request, rev: str | None = None):
        learner = identity(request)
        spec = REFERENCE.get(clip_id)
        if not spec or learner["role"] not in spec["roles"]:
            raise HTTPException(403, "This reference is not for your role.")
        entry = approved_companions(root, learner["role"]).get(clip_id)
        if not entry:
            raise HTTPException(404, "Reference video not available.")
        if rev is not None and rev != entry["sha256"]:
            raise HTTPException(409, "The video changed. Reopen the library.")
        return FileResponse(entry["path"], media_type="video/mp4")

    @app.get("/api/training/video/{lesson_id}")
    def video(lesson_id: str, request: Request, rev: str | None = None):
        _, _, entry = media_lesson(request, lesson_id)
        if rev is not None and rev != entry["revision"]:
            raise HTTPException(409, "The video changed. Reopen the lesson.")
        return FileResponse(entry["path"], media_type="video/mp4")

    @app.get("/api/training/prelesson/{lesson_id}")
    def prelesson(lesson_id: str, request: Request):
        learner, lesson, entry = media_lesson(request, lesson_id)
        state = prelesson_state(learner, lesson, entry)
        return {**state, "revision": entry["revision"],
                "questions": [row for row, _ in prelesson_questions(lesson, learner, entry)] if state["acknowledged"] else []}

    class PrelessonAnswer(BaseModel):
        revision: str = Field(max_length=64)
        answers: dict[str, str] = Field(default_factory=dict)

    @app.post("/api/training/prelesson/{lesson_id}/acknowledge")
    def acknowledge(lesson_id: str, payload: PrelessonAnswer, request: Request):
        learner, lesson, entry = media_lesson(request, lesson_id)
        if payload.revision != entry["revision"]:
            raise HTTPException(409, "The video changed. Reopen the lesson.")
        store.execute(
            "INSERT INTO prelessons(learner_id,lesson,version,revision,acknowledged) VALUES (?,?,?,?,1) ON CONFLICT(learner_id,lesson,version,revision) DO UPDATE SET acknowledged=1",
            (learner["id"], lesson["id"], VERSION, entry["revision"]),
        )
        return prelesson(lesson_id, request)

    @app.post("/api/training/prelesson/{lesson_id}/check")
    def check_prelesson(lesson_id: str, payload: PrelessonAnswer, request: Request):
        learner, lesson, entry = media_lesson(request, lesson_id)
        if payload.revision != entry["revision"] or not prelesson_state(learner, lesson, entry)["acknowledged"]:
            raise HTTPException(409, "Watch and acknowledge the current video first.")
        questions = prelesson_questions(lesson, learner, entry)
        passed = all(secrets.compare_digest(payload.answers.get(row["id"], ""), correct) for row, correct in questions)
        if passed:
            store.execute("UPDATE prelessons SET passed=1 WHERE learner_id=? AND lesson=? AND version=? AND revision=?",
                          (learner["id"], lesson["id"], VERSION, entry["revision"]))
        return {"passed": passed, "feedback": "Knowledge check passed. Start a fresh independent practice." if passed else "Review the video and try the questions again. No practice has been scored."}

    @app.post("/api/training/enrol")
    def enrol(payload: Enrol, response: Response):
        if payload.role not in current_roles() or not payload.name.strip():
            raise HTTPException(422, "Enter a practice name and choose your duty.")
        id = str(uuid.uuid4())
        try:
            store.execute(
                "INSERT INTO learners(id,name,role,pin) VALUES (?,?,?,?)", (id, payload.name.strip(), payload.role, hash_pin(payload.pin))
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "That practice name is already in use. Choose Continue or use another name.")
        set_identity(response, id)
        return store.learner(id)

    @app.post("/api/training/sign-in")
    def sign_in(payload: SignIn, request: Request, response: Response):
        # A device-local limiter also covers incorrect names without disclosing the roster.
        from app.core.rate_limit import _enforce_memory_limit

        _enforce_memory_limit("training-sign-in", 10, 60)
        learner = store.one("SELECT * FROM learners WHERE lower(name)=lower(?)", (payload.name.strip(),))
        if not learner or not valid_pin(payload.pin, learner["pin"]):
            raise HTTPException(401, "The practice name or passcode did not match. Check both, or ask your trainer for help.")
        if learner["role"] not in current_roles():
            raise HTTPException(403, "Use a practice profile for this training package.")
        set_identity(response, learner["id"])
        return store.learner(learner["id"])

    @app.post("/api/training/sign-out")
    def sign_out(request: Request, response: Response):
        raw = request.cookies.get(COOKIE, "")
        store.execute("DELETE FROM sessions WHERE token=?", (hashlib.sha256(raw.encode()).hexdigest(),))
        response.delete_cookie(COOKIE)
        response.delete_cookie(ATTEMPT_COOKIE)
        return {"ok": True}

    def public_free(free, role):
        return {"id": free["id"], "route": "/kitchen" if role == "kitchen" else "/pos"} if free else None

    def replace_free(learner, expected=None):
        id = str(uuid.uuid4())
        path = root / ("free-" + id + ".sqlite")
        previous = None
        committed = False
        try:
            fixture = prepare(path, {"id": "free-practice", "kind": "kitchenfinal" if learner["role"] == "kitchen" else "free"}, values(id, "free"), learner["role"])
            with store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                current = db.execute("SELECT id,version FROM free_practice WHERE learner_id=?", (learner["id"],)).fetchone()
                if expected and (not current or current["id"] != expected or current["version"] != VERSION):
                    raise HTTPException(409, "Practice was reset in another tab. Reopen Free Practice from Lessons.")
                if not expected and current and current["version"] == VERSION:
                    return public_free(current, learner["role"])
                previous = current["id"] if current else None
                db.execute(
                    "INSERT OR REPLACE INTO free_practice(learner_id,id,version,fixture) VALUES (?,?,?,?)",
                    (learner["id"], id, VERSION, json.dumps(fixture)),
                )
            committed = True
        finally:
            if not committed:
                path.unlink(missing_ok=True)
        if previous:
            # A request already in progress can hold the previous local file open on Windows.
            try:
                (root / ("free-" + previous + ".sqlite")).unlink(missing_ok=True)
            except PermissionError:
                pass
        return public_free({"id": id}, learner["role"])

    @app.post("/api/training/free/open")
    def open_free(request: Request):
        learner = identity(request)
        existing = store.free(learner["id"])
        if existing and existing["version"] == VERSION:
            return public_free(existing, learner["role"])
        return replace_free(learner)

    @app.post("/api/training/free/reset")
    def reset_free(request: Request):
        learner, attempt = attempt_for(request, True)
        if attempt["mode"] != "free":
            raise HTTPException(409, "Open Free Practice before resetting it.")
        return replace_free(learner, expected=attempt["id"])

    @app.get("/api/training/me")
    def me(request: Request):
        learner = identity(request)
        free = store.free(learner["id"])
        return {
            **report(learner),
            "attempt": public_attempt(store.attempt(learner)),
            "free_practice": public_free(free, learner["role"]) if free and free["version"] == VERSION else None,
        }

    class Workspace(BaseModel):
        route: str = Field(max_length=80)
        state: dict

    @app.get("/api/training/workspace")
    def workspace_read(request: Request, route: str):
        _, attempt = attempt_for(request)
        saved = json.loads(attempt.get("workspace") or "{}")
        return {"state": saved.get(route, {})}

    @app.post("/api/training/workspace")
    def workspace_write(payload: Workspace, request: Request):
        _, attempt = attempt_for(request, True)
        if attempt["status"] != "active":
            raise HTTPException(409, "This completed attempt is preserved.")
        if payload.route not in {"/pos", "/sessions", "/cash-movements"} or len(json.dumps(payload.state)) > 50000:
            raise HTTPException(422, "Keep this practice form within the supported size.")
        saved = json.loads(attempt.get("workspace") or "{}")
        saved[payload.route] = payload.state
        if attempt["mode"] == "free":
            store.execute("UPDATE free_practice SET workspace=? WHERE id=?", (json.dumps(saved), attempt["id"]))
        else:
            store.execute("UPDATE attempts SET workspace=? WHERE id=?", (json.dumps(saved), attempt["id"]))
        return {"ok": True}

    class Start(BaseModel):
        lesson: str
        mode: str

    @app.post("/api/training/start")
    def start(payload: Start, request: Request, response: Response):
        learner = identity(request)
        lesson = course_by_id.get(payload.lesson)
        if not lesson or learner["role"] not in lesson["roles"] or lesson["id"] in preview_ids and not preview_enabled:
            raise HTTPException(403, "Choose a lesson assigned to your duty.")
        entry = media.entries(learner["role"], only_lesson=lesson["id"]).get(lesson["id"])
        if lesson["id"] in preview_ids:
            revision = preview_revision(learner, lesson, entry)
            if revision is None:
                raise HTTPException(409, "The approved video is unavailable. Ask your trainer to check it.")
            if not preview_unlocked(learner, lesson, revision):
                raise HTTPException(409, "Ask your trainer to open this owner-preview practice after the current lesson.")
        if payload.mode not in ({"review"} if lesson["kind"] == "read" else {"guided", "assisted", "independent"}):
            raise HTTPException(422, "Choose a practice stage.")
        history = store.history(learner["id"])
        passed = {h["mode"] for h in history if h["lesson"] == lesson["id"] and h["version"] == VERSION and h["status"] == "passed"}
        revision = None
        if entry:
            if payload.mode not in {"independent", "review"}:
                raise HTTPException(409, "Watch the published video and pass its questions, then start independent practice.")
            if not prelesson_state(learner, lesson, entry)["passed"]:
                raise HTTPException(409, "Pass the current video knowledge check before starting practice.")
            revision = entry["revision"]
        if not revision and (payload.mode == "assisted" and "guided" not in passed or payload.mode == "independent" and not {"guided", "assisted"} <= passed):
            raise HTTPException(409, "Complete guided practice, then practice with help available.")
        if lesson["module"] == "J":
            completed = set(report(learner)["completed"])
            required = {row["id"] for row in course_lessons if learner["role"] in row["roles"] and row["module"] != "J"}
            if not required <= completed:
                raise HTTPException(409, "Complete your assigned independent tasks before the final shift.")
        id = str(uuid.uuid4())
        fixture = values(id, payload.mode)
        path = root / ("attempt-" + id + ".sqlite")
        try:
            fixture = prepare(path, lesson, fixture, learner["role"])
            with store.connect() as db:
                db.execute("UPDATE attempts SET status='paused' WHERE id=? AND status='active'", (learner["current_attempt"],))
                db.execute(
                    "INSERT INTO attempts(id,learner_id,lesson,mode,version,fixture,prelesson_revision) VALUES (?,?,?,?,?,?,?)",
                    (id, learner["id"], lesson["id"], payload.mode, VERSION, json.dumps(fixture), revision),
                )
                db.execute("UPDATE learners SET current_attempt=? WHERE id=?", (id, learner["id"]))
        except Exception:
            # Failed fixture creation never replaces the learner's existing attempt.
            raise
        response.set_cookie(ATTEMPT_COOKIE, id, samesite="strict")
        return public_attempt(store.attempt(store.learner(learner["id"])))

    class Draft(BaseModel):
        step: int = Field(default=0, ge=0, le=100)
        note: str = Field(default="", max_length=2000)
        answer: str = Field(default="", max_length=100)

    @app.post("/api/training/draft")
    def draft(payload: Draft, request: Request):
        _, attempt = attempt_for(request, True, lesson_only=True)
        if attempt["status"] != "active":
            raise HTTPException(409, "This attempt is preserved. Start another practice to change it.")
        store.execute("UPDATE attempts SET step=?,note=?,answer=? WHERE id=?", (payload.step, payload.note, payload.answer, attempt["id"]))
        return {"ok": True}

    @app.post("/api/training/hint")
    def hint(request: Request):
        learner, attempt = attempt_for(request, True, lesson_only=True)
        if attempt["status"] != "active":
            raise HTTPException(409, "This attempt is already preserved.")
        store.execute("UPDATE attempts SET hints=hints+1 WHERE id=?", (attempt["id"],))
        return public_attempt(store.attempt(learner))

    @app.post("/api/training/check")
    def check(request: Request):
        learner, attempt = attempt_for(request, True, lesson_only=True)
        if attempt["status"] != "active":
            return public_attempt(attempt)
        lesson = for_role(course_by_id[attempt["lesson"]], learner["role"])
        engine = engine_for(root / ("attempt-" + attempt["id"] + ".sqlite"))
        try:
            with Session(engine) as db:
                checks = verify(db, lesson, attempt["fixture"], store.all("SELECT * FROM events WHERE attempt=?", (attempt["id"],)))
        finally:
            engine.dispose()
        correct = hashlib.sha256((attempt["id"] + lesson["correct"]).encode()).hexdigest()[:24]
        if not attempt.get("prelesson_revision"):
            checks.append(
                dict(passed=secrets.compare_digest(attempt["answer"], correct), message="Check the decision question before finishing.")
            )
        passed = all(c["passed"] for c in checks)
        state = "passed_with_help" if passed and (attempt["mode"] == "independent" or attempt.get("prelesson_revision")) and attempt["hints"] else "passed" if passed else "active"
        result = dict(
            passed=passed,
            checks=checks,
            feedback=lesson["rule"] if passed else "Review the points below, make the change, then check again.",
        )
        store.execute(
            "UPDATE attempts SET status=?,result=?,checks=checks+1,finished_at=? WHERE id=?",
            (state, json.dumps(result), datetime.now(timezone.utc).isoformat() if passed else None, attempt["id"]),
        )
        return public_attempt(store.attempt(learner))

    class Resume(BaseModel):
        id: str

    @app.post("/api/training/resume")
    def resume(payload: Resume, request: Request, response: Response):
        learner = identity(request)
        previous = store.one("SELECT * FROM attempts WHERE id=? AND learner_id=?", (payload.id, learner["id"]))
        if not previous or previous["version"] != VERSION or previous["lesson"] in preview_ids and not preview_enabled:
            raise HTTPException(404, "Choose a current saved attempt from your history.")
        if previous["lesson"] in preview_ids and not preview_attempt_current(learner, previous):
            raise HTTPException(409, "Your earlier work is kept. Start a fresh owner-preview practice after the current video and trainer check.")
        with store.connect() as db:
            db.execute("UPDATE attempts SET status='paused' WHERE id=? AND status='active'", (learner["current_attempt"],))
            db.execute("UPDATE attempts SET status='active' WHERE id=? AND status='paused'", (previous["id"],))
            db.execute("UPDATE learners SET current_attempt=? WHERE id=?", (previous["id"], learner["id"]))
        response.set_cookie(ATTEMPT_COOKIE, previous["id"], samesite="strict")
        return public_attempt(store.attempt(store.learner(learner["id"])))

    @app.get("/api/training/report")
    def learner_report(request: Request):
        return report(identity(request))

    def trainer(request):
        if not secrets.compare_digest(request.headers.get("x-training-trainer", ""), (root / "trainer-key").read_text().strip()):
            raise HTTPException(403, "Enter the trainer access key from the training folder.")


    class PreviewUnlock(BaseModel):
        learner: str
        lesson: str
        revision: str = Field(min_length=1, max_length=64)

    @app.post("/api/training/breakfast-preview/unlock")
    def unlock_breakfast_preview(payload: PreviewUnlock, request: Request):
        trainer(request)
        if not preview_enabled:
            raise HTTPException(403, "Breakfast practice is owner preview only.")
        learner = store.learner(payload.learner)
        lesson = course_by_id.get(payload.lesson)
        if not learner or learner["role"] not in current_roles() or not lesson or lesson["id"] not in preview_ids or learner["role"] not in lesson["roles"]:
            raise HTTPException(422, "Choose the assigned breakfast preview lesson.")
        entry = media.entries(learner["role"], only_lesson=lesson["id"]).get(lesson["id"])
        revision = preview_revision(learner, lesson, entry)
        if revision is None:
            raise HTTPException(409, "The approved video is unavailable. Check the local media file.")
        if payload.revision != revision:
            raise HTTPException(409, "The video or preview mode changed. Refresh the trainer review before opening practice.")
        if entry and not prelesson_state(learner, lesson, entry)["passed"]:
            raise HTTPException(409, "Watch the approved video and pass its questions before opening practice.")
        store.execute("INSERT INTO breakfast_preview_unlocks(learner_id,lesson,version,media_revision) VALUES(?,?,?,?) "
                      "ON CONFLICT(learner_id,lesson,version) DO UPDATE SET media_revision=excluded.media_revision,created_at=CURRENT_TIMESTAMP",
                      (learner["id"], lesson["id"], VERSION, revision))
        return report(learner)

    @app.get("/api/training/trainer")
    def trainer_report(request: Request):
        trainer(request)
        return [report(store.learner(row["id"])) for row in store.all("SELECT id,role FROM learners ORDER BY name") if row["role"] in current_roles()]

    class Review(BaseModel):
        learner: str
        decision: str
        note: str = Field(min_length=1, max_length=2000)
        reviewer: str = Field(min_length=1, max_length=80)

    @app.post("/api/training/review")
    def review(payload: Review, request: Request):
        trainer(request)
        learner = store.learner(payload.learner)
        if not learner or learner["role"] not in current_roles() or payload.decision not in {"approved", "practise_again"}:
            raise HTTPException(422, "Choose a learner and a review result.")
        if payload.decision == "approved" and not report(learner)["course_complete"]:
            raise HTTPException(409, "Complete the assigned independent work before signing off the course.")
        store.execute(
            "INSERT INTO reviews(learner_id,decision,note,reviewer,version) VALUES (?,?,?,?,?)",
            (learner["id"], payload.decision, payload.note, payload.reviewer, VERSION),
        )
        return report(learner)

    @app.get("/api/training/evidence/{id}")
    def evidence(id: str, request: Request):
        trainer(request)
        attempt = store.one("SELECT * FROM attempts WHERE id=?", (id,))
        if not attempt:
            raise HTTPException(404, "This practice record was not found.")
        learner = store.learner(attempt["learner_id"])
        if not learner or learner["role"] not in current_roles():
            raise HTTPException(403, "Use the matching role practice package.")
        from app.services.pos_service import list_cash_movements, list_orders, list_register_sessions

        engine = engine_for(root / ("attempt-" + attempt["id"] + ".sqlite"))
        try:
            with Session(engine) as db:
                records = dict(orders=list_orders(db), sessions=list_register_sessions(db), cash_movements=list_cash_movements(db))
        finally:
            engine.dispose()
        return dict(lesson=course_by_id[attempt["lesson"]]["title"], records=records)

    class ResetPasscode(BaseModel):
        learner: str
        passcode: str = Field(min_length=6, max_length=64)

    @app.post("/api/training/reset-passcode")
    def reset_passcode(payload: ResetPasscode, request: Request):
        trainer(request)
        learner = store.learner(payload.learner)
        if not learner or learner["role"] not in current_roles():
            raise HTTPException(404, "This practice profile was not found.")
        with store.connect() as db:
            db.execute("UPDATE learners SET pin=? WHERE id=?", (hash_pin(payload.passcode), payload.learner))
            db.execute("DELETE FROM sessions WHERE learner_id=?", (payload.learner,))
        return {"ok": True}

    @app.get("/api/registers/accounting-accounts")
    def accounts(user=Depends(require_permissions("registers.manage"))):
        return ACCOUNTS

    @app.get("/api/sync/status")
    def status(request: Request):
        attempt_for(request)
        return dict(
            ok=True,
            status="healthy",
            environment="training",
            training_fixture=True,
            sales_ready=True,
            integrations_ready=True,
            reasons=[],
            database={"ok": True, "migration": {"requires_upgrade": False}, "training_fixture": True},
            accounting_api={"ok": True, "reachable": True, "training_fixture": True},
            outbox={"pending": 0, "failed": 0, "blocked": 0, "attention_required": 0},
            sync_worker={"is_stale": False, "training_fixture": True},
        )

    stream_tickets = {}

    class PracticeStream(BaseModel):
        station: str | None = Field(default=None, max_length=64)
        device_id: str | None = Field(default=None, max_length=128)

    @app.post("/api/kitchen/stream-ticket")
    def kitchen_stream(payload: PracticeStream, request: Request, user=Depends(require_permissions("kitchen.view"))):
        learner, attempt = attempt_for(request)
        now = time.monotonic()
        for key in [key for key, value in stream_tickets.items() if value["expires"] < now]:
            stream_tickets.pop(key, None)
        ticket = secrets.token_urlsafe(32)
        stream_tickets[ticket] = dict(learner=learner["id"], attempt=attempt["id"], station=payload.station or "", expires=now + 30)
        return {"ticket": ticket, "expires_in_seconds": 30}

    @app.get("/api/kitchen/stream")
    async def practice_stream(request: Request, ticket: str, station: str = ""):
        grant = stream_tickets.get(ticket)
        learner = identity(request)
        if (
            not grant
            or grant["expires"] < time.monotonic()
            or grant["learner"] != learner["id"]
            or grant["station"] != station
        ):
            raise HTTPException(401, "This practice connection expired. Reopen the station view.")
        attempt_for(request, selected=grant["attempt"])
        stream_tickets.pop(ticket, None)

        async def frames():
            yield 'event: hello\ndata: {"training":true}\n\n'
            for _ in range(9):
                await asyncio.sleep(2)
                if await request.is_disconnected():
                    return
                yield 'event: ticket_updated\ndata: {"training":true}\n\n'
            yield "event: stream_expiring\ndata: {}\n\n"

        return StreamingResponse(frames(), media_type="text/event-stream", headers={"Cache-Control": "no-cache, no-store"})

    @app.get("/api/recipes/ticket/{line_id}")
    def demo_ticket_recipe(line_id: int, request: Request, db: Session = Depends(get_db),
                           _=Depends(require_permissions("kitchen.view", "recipes.view"))):
        # Training never calls live Inventory. Only the assigned fictional item
        # can show the illustrative card in this participant's local database.
        _, attempt = attempt_for(request)
        line = db.get(PosOrderLine, line_id)
        if not line or line.catalog_item_id != attempt["fixture"].get("item_id"):
            return {"availability": "unlinked"}
        return {
            "availability": "available", "recipe_version": "Fictional practice card",
            "service_ingredients": "Practice base | 1 portion\nPractice garnish | 1 portion",
            "service_steps": "Check the assigned ticket and note.\nSet out one labeled practice portion.",
            "prep_ingredients": "Practice base | 1 demo batch",
            "prep_steps": "Review the batch label.\nCount and label the practice portions.",
            "prep_yield": "8 practice portions",
        }


    # Replace only the breakfast bridge inside the independent training process.
    # The live router is still included below, but these earlier exact routes
    # never contact Accounting or require its credentials.
    from app.services.breakfast_orders import (
        BreakfastCreate,
        BreakfastQuoteChanged,
        BreakfastUnavailable,
        create_breakfast_order,
        list_choices,
    )
    from training.breakfast import allowance, gateway

    @app.get("/api/breakfast/choices")
    def practice_breakfast_choices(request: Request, db: Session = Depends(get_db),
                                   _=Depends(require_permissions("orders.manage"))):
        _, attempt = attempt_for(request)
        if not preview_enabled or attempt["lesson"] != "BF-CASHIER-01":
            raise HTTPException(403, "Breakfast practice is not part of this task.")
        fixture = attempt["fixture"]
        return {"allowances": [allowance(db, fixture)], "catalog": list_choices(db), "service_date": fixture["date"]}

    @app.post("/api/breakfast/orders")
    def practice_breakfast_order(payload: BreakfastCreate, request: Request, db: Session = Depends(get_db),
                                 user=Depends(require_permissions("orders.manage"))):
        _, attempt = attempt_for(request, True)
        if not preview_enabled or attempt["lesson"] != "BF-CASHIER-01":
            raise HTTPException(403, "Breakfast practice is not part of this task.")
        try:
            return create_breakfast_order(db, payload, user.id, gateway=gateway(db, attempt["fixture"]))
        except BreakfastQuoteChanged as exc:
            db.rollback()
            raise HTTPException(409, {"code": "breakfast_quote_changed", "message": str(exc)}) from exc
        except BreakfastUnavailable as exc:
            db.rollback()
            raise HTTPException(503, str(exc)) from exc
        except ValueError as exc:
            db.rollback()
            raise HTTPException(400, str(exc)) from exc

    app.include_router(api_router, prefix="/api")
    return app
