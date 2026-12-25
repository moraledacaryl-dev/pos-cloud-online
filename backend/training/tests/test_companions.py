import hashlib
import json

from test_course import enrol, ok

from training.companions import REFERENCE


def test_reference_library_is_role_scoped_and_never_assessed(training, monkeypatch):
    _, client, root = training
    content = b"companion route hash-bound test fixture"
    digest = hashlib.sha256(content).hexdigest()
    key = "ref-test"
    monkeypatch.setitem(REFERENCE, key, {
        "title": "Test reference", "roles": ["cashier"], "group": "staff",
        "file": "reference.mp4", "sha256": digest, "note": "No grades.",
    })
    folder = root / "approved-media"
    folder.mkdir(exist_ok=True)
    path = folder / "reference.mp4"
    path.write_bytes(content)
    manifest = folder / "companion-manifest.json"
    entry = {"approved": True, "file": path.name, "sha256": digest}
    def publish(group="staff", value=entry):
        manifest.write_text(json.dumps({"group": group, "entries": {key: value}}), encoding="utf-8")
    publish()
    route = "/api/training/companion/" + key
    assert client.get(route).status_code == 401
    enrol(client, "cashier")
    assert len(ok(client.get("/api/training/catalogue"))["lessons"]) == 45
    refs = [row for row in ok(client.get("/api/training/videos"))["videos"] if row.get("reference")]
    assert [row["lesson"] for row in refs] == [key]
    assert client.get(route).content == content
    assert client.get(route, headers={"Range": "bytes=0-6"}).status_code == 206
    assert client.get(route + "?rev=" + "0" * 64).status_code == 409
    assert client.get("/api/training/prelesson/" + key).status_code >= 400
    assert client.post("/api/training/prelesson/" + key + "/acknowledge", json={"revision": digest}).status_code >= 400
    assert client.post("/api/training/start", json={"lesson": key, "mode": "independent"}).status_code >= 400
    assert not ok(client.get("/api/training/me"))["history"]
    publish("manager")
    assert client.get(route).status_code == 404
    publish(value={**entry, "approved": False})
    assert client.get(route).status_code == 404
    publish()
    path.write_bytes(b"changed")
    assert client.get(route).status_code == 404
    path.write_bytes(content)
    enrol(client, "kitchen", name="Other assigned role")
    assert client.get(route).status_code == 403
