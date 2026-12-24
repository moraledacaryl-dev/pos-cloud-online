import hashlib
import json

from test_course import begin, enrol, ok, solve

from training.curriculum import BY_ID


def publish(root, lesson="open-shift", name="demo.mp4", content=b"fixture-not-a-real-video"):
    folder = root / "approved-media"
    folder.mkdir(exist_ok=True)
    (folder / name).write_bytes(content)
    revision = hashlib.sha256(content).hexdigest()
    (folder / "manifest.json").write_text(json.dumps({lesson: {"approved": True, "file": name, "sha256": revision}}))
    return revision


def test_missing_media_preserves_legacy_and_closes_unauthorized(training):
    _, client, _ = training
    assert client.get("/api/training/videos").status_code == 401
    enrol(client, "cashier")
    videos = ok(client.get("/api/training/videos"))["videos"]
    assert videos and not any(v["published"] for v in videos)
    assert client.get("/api/training/video/open-shift").status_code == 404
    assert client.get("/api/training/video/kitchen-final").status_code == 403


def test_video_questions_then_independent_actual_practice(training):
    app, client, root = training
    enrol(client, "cashier")
    revision = publish(root)
    videos = ok(client.get("/api/training/videos"))["videos"]
    assert next(v for v in videos if v["lesson"] == "open-shift")["published"]
    assert client.get("/api/training/video/open-shift").content == b"fixture-not-a-real-video"
    assert client.get("/api/training/video/open-shift", headers={"Range": "bytes=0-6"}).status_code == 206
    assert client.post("/api/training/start", json={"lesson":"open-shift","mode":"independent"}).status_code == 409
    path = "/api/training/prelesson/open-shift"
    assert ok(client.get(path))["questions"] == []
    ack = ok(client.post(path+"/acknowledge", json={"revision": revision}))
    assert len(ack["questions"]) == 2 and all("correct" not in item for item in ack["questions"])
    assert not ok(client.post(path+"/check", json={"revision":revision,"answers":{}}))["passed"]
    texts = [BY_ID["open-shift"]["correct"], "Ask the lead to verify the correct drawer and session before recording sales."]
    answers = {question["id"]: next(choice["id"] for choice in question["choices"] if choice["text"] == text)
               for question, text in zip(ack["questions"], texts)}
    assert ok(client.post(path+"/check", json={"revision":revision,"answers":answers}))["passed"]
    attempt = begin(client,"open-shift","independent")
    assert attempt["prelesson"] and attempt["choices"] == [] and attempt["steps"] == []
    assert not attempt["rule"] and not attempt["question"] and not attempt["problem"]
    assert not ok(client.post("/api/training/check", json={}))["result"]["passed"]
    solve(app, client, attempt)
    assert ok(client.post("/api/training/check", json={}))["status"] == "passed"
    changed = publish(root,content=b"changed demonstration")
    assert changed != revision
    assert ok(client.get(path))["questions"] == []
    assert client.post("/api/training/start", json={"lesson":"open-shift","mode":"independent"}).status_code == 409


def test_unapproved_or_replaced_files_are_never_served(training):
    _, client, root = training
    enrol(client, "cashier")
    publish(root)
    (root/"approved-media"/"demo.mp4").write_bytes(b"replaced")
    assert client.get("/api/training/video/open-shift").status_code == 404
    manifest = root/"approved-media"/"manifest.json"
    manifest.write_text(json.dumps({"open-shift":{"approved":True,"file":"../progress.sqlite","sha256":"0"*64}}))
    assert client.get("/api/training/video/open-shift").status_code == 404


def test_role_specific_media_isolated_and_unapproved_override_fails_closed(training):
    _, client, root = training
    folder = root / "approved-media"
    folder.mkdir(exist_ok=True)
    def clip(name, content, approved=True):
        (folder / name).write_bytes(content)
        return {"approved": approved, "file": name, "sha256": hashlib.sha256(content).hexdigest()}
    kitchen = clip("kitchen.mp4", b"kitchen-only")
    cafe = clip("cafe.mp4", b"cafe-only")
    shared = clip("shared.mp4", b"shared")
    manifest = folder / "manifest.json"
    entries = {"kitchen:acknowledge": kitchen, "cafe:acknowledge": cafe, "prepare": shared,
               "cafe:prepare": {**cafe, "approved": False}, "cashier:acknowledge": cafe}
    manifest.write_text(json.dumps(entries))
    enrol(client, "kitchen", name="Kitchen sample")
    assert client.get("/api/training/video/acknowledge").content == b"kitchen-only"
    assert client.get("/api/training/video/prepare").content == b"shared"
    enrol(client, "cafe", name="Cafe sample")
    assert client.get("/api/training/video/acknowledge").content == b"cafe-only"
    assert client.get("/api/training/video/prepare").status_code == 404
    ack = ok(client.post("/api/training/prelesson/acknowledge/acknowledge", json={"revision": cafe["sha256"]}))
    assert len(ack["questions"]) == 2
    assert client.post("/api/training/prelesson/acknowledge/acknowledge", json={"revision": kitchen["sha256"]}).status_code == 409
    enrol(client, "manager", name="Manager sample")
    assert client.get("/api/training/video/acknowledge").status_code == 404
    enrol(client, "cashier", name="Cashier sample")
    assert client.get("/api/training/video/acknowledge").status_code == 403


def test_daily_indicators_is_manager_only_and_requires_video_then_read(training):
    app, client, root = training
    revision = publish(root, lesson="manager:daily-indicators")
    enrol(client, "cashier", name="Dashboard cashier")
    assert client.get("/api/training/video/daily-indicators").status_code == 403
    enrol(client, "manager", name="Dashboard manager")
    assert client.post("/api/training/start", json={"lesson":"daily-indicators","mode":"review"}).status_code == 409
    path = "/api/training/prelesson/daily-indicators"
    ack = ok(client.post(path+"/acknowledge", json={"revision": revision}))
    texts = [BY_ID["daily-indicators"]["correct"], "Refunds recorded on today’s settled orders."]
    answers = {q["id"]: next(c["id"] for c in q["choices"] if c["text"] == t)
               for q, t in zip(ack["questions"], texts)}
    assert ok(client.post(path+"/check", json={"revision":revision,"answers":answers}))["passed"]
    attempt = begin(client,"daily-indicators","review")
    assert not ok(client.post("/api/training/check",json={}))["result"]["passed"]
    solve(app, client, attempt)
