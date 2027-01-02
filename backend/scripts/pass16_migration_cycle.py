"""Pass 16 migration round-trip and rollback safety on disposable restored POS data.

Runs only in GitHub CI against pos_pass16_restore_ci on loopback PostgreSQL.
Uses the synthetic recovered paid sale; never touches live services or DB.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

import psycopg

BACKEND = Path(__file__).resolve().parents[1]
PREVIOUS = "0012_catalog_pricing_rules"
PRICING = "0013_generic_selling_rules"
PASSWORD = "0014_staff_password_change"
ORDER_IDENTITY = "0015_order_create_idempotency"
BREAKFAST = "0016_breakfast_reservation"
DRINK = "0017_breakfast_drink_task"
BOOKING = "0018_booking_provider_identity"
CURRENT = "0019_pos_modifier_evidence"
TABLES = (
    "users", "outlets", "registers", "register_sessions", "catalog_items",
    "pos_orders", "pos_order_lines", "pos_order_payments",
    "cash_movements", "sync_outbox_events", "audit_logs", "in_house_booking_snapshots",
)


def guard() -> str:
    source = os.environ.get("DATABASE_URL", "")
    target = os.environ.get("TARGET_DATABASE_URL", "")
    for value, database in (
        (source, "pos_pass16_source"),
        (target, "pos_pass16_restore_ci"),
    ):
        url = urlsplit(value)
        if not (
            url.scheme in {"postgresql", "postgresql+psycopg"}
            and url.hostname == "127.0.0.1"
            and url.port == 5432
            and url.username == "pos"
            and url.path == "/" + database
            and not url.query and not url.fragment
        ):
            raise RuntimeError("Migration CI refuses non-disposable PostgreSQL target")
    if not (
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("PASS16_MIGRATION_CI") == "1"
        and os.environ.get("ENVIRONMENT") == "test"
    ):
        raise RuntimeError("Migration rehearsal requires isolated GitHub CI")
    return target.replace("postgresql+psycopg://", "postgresql://", 1)


def db_state(url: str) -> tuple[str, set[str], dict[str, tuple[int, str]]]:
    with psycopg.connect(url) as conn:
        revision = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        columns = {
            item[0] for item in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name IN ('catalog_items', 'users', 'pos_orders', 'pos_order_lines', 'in_house_booking_snapshots')"
            )
        }
        digests = {}
        for table in TABLES:
            # 0013 selling rules and the 0014 pending-password flag do not
            # exist at earlier revisions. Verify their state separately while
            # hashing every original account and all financial records.
            expr = ("to_jsonb(t) - 'pricing_tags_json' - 'conditional_prices_json'"
                    if table == "catalog_items" else
                    "to_jsonb(t) - 'must_change_password'" if table == "users" else
                    "to_jsonb(t) - 'creation_payload_digest' - 'breakfast_reservation_id' - 'breakfast_booking_key' - 'creation_modifier_presence'" if table == "pos_orders" else
                    "to_jsonb(t) - 'modifier_evidence_json'" if table == "pos_order_lines" else
                    "to_jsonb(t) - 'provider_identity_json' - 'provider_accounting_booking_id'" if table == "in_house_booking_snapshots" else "to_jsonb(t)")
            rows = [
                row[0] for row in conn.execute(
                    f"SELECT {expr} FROM {table} t ORDER BY id"
                )
            ]
            payload = json.dumps(rows, sort_keys=True, separators=(",", ":"), default=str)
            digests[table] = (len(rows), hashlib.sha256(payload.encode()).hexdigest())
        assert digests["pos_orders"][0] == 1
        assert digests["pos_order_payments"][0] == 2
        assert digests["sync_outbox_events"][0] == 3
        assert digests["cash_movements"][0] == 1
        order = conn.execute(
            "SELECT total_amount, paid_amount, balance_due FROM pos_orders "
            "WHERE order_no = 'PASS16-SALE-1'"
        ).fetchone()
        assert tuple(str(x) for x in order) == ("180.00", "180.00", "0.00"), order
        tenders = conn.execute(
            "SELECT reference_no, amount_applied FROM pos_order_payments "
            "ORDER BY reference_no"
        ).fetchall()
        assert [(r[0], str(r[1])) for r in tenders] == [
            ("PASS16-CASH", "123.45"), ("PASS16-GCASH", "56.55")
        ], tenders
    return revision, columns, digests


def verify(url: str, revision: str, baseline: dict[str, tuple[int, str]]) -> None:
    actual, columns, current = db_state(url)
    assert actual == revision, (actual, revision)
    for field in ("pricing_tags_json", "conditional_prices_json"):
        assert (field in columns) == (revision != PREVIOUS), (field, revision)
    assert ("must_change_password" in columns) == (revision in {PASSWORD, ORDER_IDENTITY, BREAKFAST, DRINK, BOOKING, CURRENT})
    assert ("creation_payload_digest" in columns) == (revision in {ORDER_IDENTITY, BREAKFAST, DRINK, BOOKING, CURRENT})
    for field in ("breakfast_reservation_id", "breakfast_booking_key"):
        assert (field in columns) == (revision in {BREAKFAST, DRINK, BOOKING, CURRENT}), (field, revision)
    for field in ("provider_identity_json", "provider_accounting_booking_id"):
        assert (field in columns) == (revision in {BOOKING, CURRENT}), (field, revision)
    for field in ("creation_modifier_presence", "modifier_evidence_json"):
        assert (field in columns) == (revision == CURRENT), (field, revision)
    with psycopg.connect(url) as conn:
        if revision == CURRENT:
            assert conn.execute("SELECT count(*) FROM pos_orders WHERE creation_modifier_presence IS NOT NULL").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM pos_order_lines WHERE modifier_evidence_json IS NOT NULL").fetchone()[0] == 0
        assert (conn.execute("SELECT to_regclass('public.breakfast_drink_tasks')").fetchone()[0] is not None) == (revision in {DRINK, BOOKING, CURRENT})
        if revision in {DRINK, BOOKING, CURRENT}:
            assert conn.execute("SELECT count(*) FROM breakfast_drink_tasks").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM users WHERE must_change_password").fetchone()[0] == 0
    assert current == baseline, "Migration changed synthetic financial/catalog source records"


def migrate(url: str, *args: str, expect_failure: bool = False, refusal: str = "0013 downgrade blocked: populated conditional pricing/tags") -> None:
    env = {
        **os.environ,
        "DATABASE_URL": url.replace("postgresql://", "postgresql+psycopg://", 1),
    }
    result = subprocess.run(
        ["alembic", *args],
        cwd=BACKEND, env=env, text=True, capture_output=True, check=False,
        timeout=120,
    )
    if expect_failure:
        assert result.returncode != 0, "Unsafe migration rollback was accepted"
        assert refusal in (
            result.stderr + result.stdout
        ), "Downgrade refused for unexpected reason"
    else:
        assert result.returncode == 0, (
            f"Alembic {' '.join(args)} failed\n{result.stderr[-1200:]}"
        )


def main() -> None:
    url = guard()
    started = time.monotonic()
    revision, columns, baseline = db_state(url)
    assert revision == CURRENT and "conditional_prices_json" in columns
    print("PASS16_MIGRATION_SOURCE_FINANCIAL_BASELINE=PASS", flush=True)

    # Previous -> current -> previous -> current, preserving every synthetic
    # sale, tender, cash movement, audit entry, outbox ID and original SKU.
    for _ in range(2):
        migrate(url, "downgrade", PREVIOUS)
        verify(url, PREVIOUS, baseline)
        migrate(url, "upgrade", CURRENT)
        verify(url, CURRENT, baseline)
    migrate(url, "check")
    print("PASS16_MIGRATION_FINANCIAL_ROUNDTRIP=PASS", flush=True)

    with psycopg.connect(url) as conn:
        updated = conn.execute(
            "UPDATE catalog_items SET pricing_tags_json = %s, "
            "conditional_prices_json = %s WHERE sku_code = 'PASS16-ITEM'",
            ('["pass16-ci-tag"]', '{"condition":"pass16-ci"}'),
        ).rowcount
        assert updated == 1
    migrate(url, "downgrade", PREVIOUS, expect_failure=True)
    assert db_state(url)[0] == CURRENT, "Refused rollback nevertheless changed migration head"
    with psycopg.connect(url) as conn:
        values = conn.execute(
            "SELECT pricing_tags_json, conditional_prices_json FROM catalog_items "
            "WHERE sku_code = 'PASS16-ITEM'"
        ).fetchone()
        assert values == ('["pass16-ci-tag"]', '{"condition":"pass16-ci"}')
        conn.execute(
            "UPDATE catalog_items SET pricing_tags_json = NULL, "
            "conditional_prices_json = NULL WHERE sku_code = 'PASS16-ITEM'"
        )
    verify(url, CURRENT, baseline)
    migrate(url, "check")
    print("PASS16_POPULATED_PRICING_DOWNGRADE_REFUSED=PASS", flush=True)

    # Explicitly rehearse the immediate prior release and prove original
    # credential hashes, session versions and account identity are preserved.
    migrate(url, "downgrade", PRICING)
    verify(url, PRICING, baseline)
    migrate(url, "upgrade", CURRENT)
    verify(url, CURRENT, baseline)
    with psycopg.connect(url) as conn:
        uid = conn.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()[0]
        assert conn.execute("UPDATE users SET must_change_password = true WHERE id = %s", (uid,)).rowcount == 1
    migrate(url, "downgrade", PRICING, expect_failure=True,
            refusal="Cannot remove required password changes while staff have temporary passwords")
    assert db_state(url)[0] == CURRENT
    with psycopg.connect(url) as conn:
        assert conn.execute("SELECT must_change_password FROM users WHERE id = %s", (uid,)).fetchone()[0] is True
        conn.execute("UPDATE users SET must_change_password = false WHERE id = %s", (uid,))
    verify(url, CURRENT, baseline)
    migrate(url, "check")
    print("PASS16_PENDING_PASSWORD_DOWNGRADE_REFUSED=PASS", flush=True)
    migrate(url, "downgrade", PASSWORD)
    verify(url, PASSWORD, baseline)
    migrate(url, "upgrade", CURRENT)
    verify(url, CURRENT, baseline)
    with psycopg.connect(url) as conn:
        assert conn.execute("UPDATE pos_orders SET creation_payload_digest = %s WHERE order_no = 'PASS16-SALE-1'", ("a"*64,)).rowcount == 1
    migrate(url, "downgrade", PASSWORD, expect_failure=True,
            refusal="Cannot remove active order creation retry identities")
    assert db_state(url)[0] == CURRENT
    with psycopg.connect(url) as conn:
        assert conn.execute("SELECT creation_payload_digest FROM pos_orders WHERE order_no = 'PASS16-SALE-1'").fetchone()[0] == "a"*64
        conn.execute("UPDATE pos_orders SET creation_payload_digest = NULL WHERE order_no = 'PASS16-SALE-1'")
    verify(url, CURRENT, baseline)
    print("PASS16_ORDER_CREATION_IDENTITY_DOWNGRADE_REFUSED=PASS", flush=True)

    # Prove the latest populated evidence cannot be dropped by a rollback.
    migrate(url, "downgrade", ORDER_IDENTITY)
    verify(url, ORDER_IDENTITY, baseline)
    migrate(url, "upgrade", CURRENT)
    verify(url, CURRENT, baseline)
    with psycopg.connect(url) as conn:
        conn.execute("UPDATE pos_orders SET breakfast_reservation_id = %s, breakfast_booking_key = %s WHERE order_no = 'PASS16-SALE-1'", ("00000000-0000-4000-8000-000000000001", "fixture:1"))
    migrate(url, "downgrade", ORDER_IDENTITY, expect_failure=True,
            refusal="Preserve breakfast reservation evidence")
    assert db_state(url)[0] == CURRENT
    with psycopg.connect(url) as conn:
        assert conn.execute("SELECT breakfast_reservation_id FROM pos_orders WHERE order_no = 'PASS16-SALE-1'").fetchone()[0] == "00000000-0000-4000-8000-000000000001"
        conn.execute("UPDATE pos_orders SET breakfast_reservation_id = NULL, breakfast_booking_key = NULL WHERE order_no = 'PASS16-SALE-1'")
    verify(url, CURRENT, baseline)
    print("PASS16_BREAKFAST_EVIDENCE_DOWNGRADE_REFUSED=PASS", flush=True)

    # The new non-sale drink table is additive. Never drop actual evidence.
    migrate(url, "downgrade", BREAKFAST)
    verify(url, BREAKFAST, baseline)
    migrate(url, "upgrade", CURRENT)
    verify(url, CURRENT, baseline)
    with psycopg.connect(url) as conn:
        order_id, line_id = conn.execute("SELECT o.id,l.id FROM pos_orders o JOIN pos_order_lines l ON l.order_id=o.id WHERE o.order_no='PASS16-SALE-1' ORDER BY l.id LIMIT 1").fetchone()
        conn.execute("INSERT INTO breakfast_drink_tasks (order_id,meal_line_id,guest_slot,drink_choice,station,status) VALUES (%s,%s,1,'brewed_coffee','cafe','served')",(order_id,line_id))
    migrate(url, "downgrade", BREAKFAST, expect_failure=True, refusal="Breakfast drink evidence exists")
    assert db_state(url)[0] == CURRENT
    with psycopg.connect(url) as conn:
        assert conn.execute("SELECT count(*) FROM breakfast_drink_tasks WHERE order_id=%s AND meal_line_id=%s AND status='served'",(order_id,line_id)).fetchone()[0] == 1
        conn.execute("DELETE FROM breakfast_drink_tasks WHERE order_id=%s AND meal_line_id=%s",(order_id,line_id))
    verify(url, CURRENT, baseline)
    print("PASS16_POPULATED_BREAKFAST_DRINK_DOWNGRADE_REFUSED=PASS", flush=True)

    # Protect server-owned booking provenance without changing any old
    # snapshots, payments, orders, or outbox records during a rollback cycle.
    migrate(url, "downgrade", DRINK)
    verify(url, DRINK, baseline)
    migrate(url, "upgrade", CURRENT)
    verify(url, CURRENT, baseline)
    with psycopg.connect(url) as conn:
        snapshot_id = conn.execute(
            "INSERT INTO in_house_booking_snapshots (stay_date, room_number, booking_status, source, "
            "is_active, beds24_booking_id, provider_identity_json, provider_accounting_booking_id) "
            "VALUES ('2026-07-16','CI-PROVENANCE','confirmed','accounting_booking_sync',true,'4242001',%s,41) "
            "RETURNING id", ('{"version":1,"state":"unavailable"}',)
        ).fetchone()[0]
    migrate(url, "downgrade", DRINK, expect_failure=True, refusal="Booking provenance exists")
    assert db_state(url)[0] == CURRENT
    with psycopg.connect(url) as conn:
        assert conn.execute("SELECT provider_accounting_booking_id FROM in_house_booking_snapshots WHERE id=%s",
                            (snapshot_id,)).fetchone()[0] == 41
        conn.execute("DELETE FROM in_house_booking_snapshots WHERE id=%s", (snapshot_id,))
    verify(url, CURRENT, baseline)
    migrate(url, "check")
    print("PASS16_POPULATED_BOOKING_PROVENANCE_DOWNGRADE_REFUSED=PASS", flush=True)

    # Verify both columns independently prevent destructive populated downgrade.
    migrate(url, "downgrade", BOOKING)
    verify(url, BOOKING, baseline)
    migrate(url, "upgrade", CURRENT)
    verify(url, CURRENT, baseline)
    for table, field in (("pos_orders", "creation_modifier_presence"),
                         ("pos_order_lines", "modifier_evidence_json")):
        with psycopg.connect(url) as conn:
            assert conn.execute(f"UPDATE {table} SET {field} = '[]'").rowcount > 0
        migrate(url, "downgrade", BOOKING, expect_failure=True,
                refusal="Original POS modifier evidence exists")
        assert db_state(url)[0] == CURRENT
        with psycopg.connect(url) as conn:
            assert conn.execute(f"SELECT count(*) FROM {table} WHERE {field} = '[]'").fetchone()[0] > 0
            conn.execute(f"UPDATE {table} SET {field} = NULL")
        verify(url, CURRENT, baseline)
    migrate(url, "check")
    print("PASS16_POPULATED_MODIFIER_EVIDENCE_DOWNGRADE_REFUSED=PASS", flush=True)

    print(f"MIGRATION_CYCLE_ELAPSED_SECONDS={int(time.monotonic() - started)}")
    print("PASS16_SYNTHETIC_MIGRATION_REHEARSAL=PASS")


if __name__ == "__main__":
    main()
