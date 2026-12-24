"""Only the changes the assigned task needs may reach the source POS routers."""

import re


def allowed_change(path, method, lesson, fixture):
    kind = lesson["kind"]
    if path == "/api/kitchen/stream-ticket" and method == "POST":
        return True
    if method not in {"POST", "PUT", "PATCH"}:
        return False
    if kind == "breakfastcash":
        return method == "POST" and (path == "/api/breakfast/orders" or bool(re.fullmatch(r"/api/orders/\d+/pay", path)))
    if kind == "breakfastkitchen":
        return method == "POST" and any(path == f"/api/kitchen/lines/{line}/status" for line in fixture["breakfast_lines"])
    order = fixture.get("order")
    session = fixture.get("session")
    if kind == "read":
        return method == "POST" and order is not None and path == f"/api/orders/{order}/resume"
    # Opening a saved order uses the source POS resume endpoint, even for a draft.
    if method == "POST" and re.fullmatch(r"/api/orders/\d+/resume", path):
        return order is None or path == f"/api/orders/{order}/resume"
    patterns = {
        "open": [("POST", "/api/register-sessions/open")],
        "takeout": [("POST", "/api/orders"), ("PUT", r"/api/orders/\d+")],
        "modifier": [("POST", "/api/orders"), ("PUT", r"/api/orders/\d+")],
        "discount": [("PUT", f"/api/orders/{order}")],
        "partialrefund": [("POST", f"/api/orders/{order}/refunds")],
        "order": [("POST", "/api/orders"), ("PUT", r"/api/orders/\d+")],
        "edit": [("PUT", f"/api/orders/{order}")],
        "hold": [("POST", f"/api/orders/{order}/hold"), ("POST", f"/api/orders/{order}/resume"), ("PUT", f"/api/orders/{order}")],
        "transfer": [("POST", f"/api/orders/{order}/transfer-table")],
        "merge": [("POST", f"/api/orders/{order}/merge-table")],
        "void": [("POST", f"/api/orders/{order}/void")],
        "refund": [("POST", f"/api/orders/{order}/refunds")],
        "availability": [
            ("PUT", f"/api/catalog/items/{fixture['item_id']}"),
            ("PUT", f"/api/catalog/items/{fixture['item_id']}/availability"),
        ],
    }
    if kind in {"cash", "change", "split", "room"}:
        choices = [("PUT", f"/api/orders/{order}"), ("POST", f"/api/orders/{order}/pay")]
    elif kind in {"paidin", "paidout", "drop"}:
        choices = [("POST", "/api/cash-movements")]
    elif kind in {"close", "variance"}:
        choices = [("POST", f"/api/register-sessions/{session}/close")]
    elif kind in {"ack", "prep", "partial", "serve", "kitchenfinal"}:
        choices = [("POST", r"/api/kitchen/lines/\d+/status")]
    elif kind == "final":
        choices = [
            ("POST", "/api/register-sessions/open"),
            ("POST", "/api/orders"),
            ("PUT", r"/api/orders/\d+"),
            ("POST", r"/api/orders/\d+/pay"),
            ("POST", r"/api/register-sessions/\d+/close"),
        ]
    else:
        choices = patterns.get(kind, [])
    return any(method == verb and re.fullmatch(pattern, path) for verb, pattern in choices)



def allowed_free_change(path, method, role):
    """Allow only rehearsal actions on the learner's fictional workspace.

    Source workflow permissions still apply; training never grants business roles.
    """
    counter = [
        ("POST", r"/api/orders"),
        ("PUT", r"/api/orders/\d+"),
        ("POST", r"/api/orders/\d+/(?:hold|resume|pay|transfer-table)"),
        ("POST", r"/api/register-sessions/(?:open|\d+/close)"),
        ("POST", r"/api/cash-movements"),
    ]
    kitchen = [("POST", r"/api/kitchen/(?:stream-ticket|lines/\d+/status)")]
    supervisor = [
        ("POST", r"/api/orders/\d+/(?:merge-table|void|refunds)"),
        ("PUT", r"/api/catalog/items/\d+/availability"),
    ]
    choices = {
        "cashier": counter,
        "kitchen": kitchen,
        "cafe": counter + kitchen,
        "manager": counter + kitchen + supervisor,
    }.get(role, [])
    return any(method == verb and re.fullmatch(pattern, path) for verb, pattern in choices)
