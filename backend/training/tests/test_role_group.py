import json

from test_course import enrol, ok


def set_group(root, group):
    folder = root / "approved-media"
    folder.mkdir(exist_ok=True)
    (folder / "role-package.json").write_text(json.dumps({"group": group}), encoding="utf-8")


def test_staff_scope_preserves_prior_profile_and_denies_manager_access(training):
    app, client, root = training
    prior = enrol(client, "manager", name="Fictional old supervisor")
    set_group(root, "staff")
    catalogue = ok(client.get("/api/training/catalogue"))
    assert set(catalogue["roles"]) == {"cashier", "kitchen", "cafe"}
    assert all("manager" not in row["roles"] for row in catalogue["lessons"])
    assert not catalogue["breakfast_owner_preview"]
    assert client.get("/api/training/me").status_code == 403
    assert client.post("/api/training/enrol", json={"name": "New manager", "role": "manager", "pin": "Practice-123"}).status_code == 422
    assert client.post("/api/training/sign-in", json={"name": prior["name"], "pin": "Practice-123"}).status_code == 403
    staff = enrol(client, "cashier", name="Fictional cashier")
    assert ok(client.get("/api/training/me"))["learner"]["id"] == staff["id"]
    proof = {"x-training-trainer": (root / "trainer-key").read_text().strip()}
    assert [entry["learner"]["id"] for entry in ok(client.get("/api/training/trainer", headers=proof))] == [staff["id"]]
    assert client.post("/api/training/reset-passcode",json={"learner":prior["id"],"passcode":"Practice-456"},headers=proof).status_code == 404
    assert app.state.store.learner(prior["id"])["role"] == "manager"


def test_manager_scope_and_malformed_marker_fail_closed(training):
    _, client, root = training
    set_group(root, "manager")
    assert set(ok(client.get("/api/training/catalogue"))["roles"]) == {"manager"}
    assert client.post("/api/training/enrol",json={"name":"Fictional cashier","role":"cashier","pin":"Practice-123"}).status_code == 422
    manager = enrol(client, "manager",name="Fictional manager")
    assert ok(client.get("/api/training/me"))["learner"]["id"] == manager["id"]
    set_group(root, "owner")
    assert not ok(client.get("/api/training/catalogue"))["roles"]
    assert client.get("/api/training/me").status_code == 403
