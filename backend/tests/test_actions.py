from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest

from backend.store import Store
from backend.tools import ActionEngine


def slot(days=1, hour=14):
    return (datetime.now() + timedelta(days=days)).replace(hour=hour, minute=0).strftime("%Y-%m-%dT%H:%M")


def booking(**extra):
    return {"customer": "Alex Morgan", "service": "consultation", "slot": slot(), **extra}


def test_booking_is_really_persisted_and_idempotent(actions, store):
    result = actions.execute("call-a", "book_appointment", booking())
    assert result["ok"] and result["status"] == "confirmed"
    repeat = actions.execute("call-a", "book_appointment", booking())
    assert repeat["appointment_id"] == result["appointment_id"] and repeat["replayed"]
    reopened = Store(store.path)
    assert reopened.actions("call-a")[0]["result"]["appointment_id"] == result["appointment_id"]
    with reopened.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM appointments").fetchone()[0] == 1


def test_reschedule_frees_old_slot_and_enforces_ownership(actions, store):
    first = actions.execute("call-a", "book_appointment", booking())
    wrong = actions.execute("call-b", "reschedule_appointment", {"appointment_id": first["appointment_id"], "slot": slot(2)})
    assert not wrong["ok"]
    result = actions.execute("call-a", "reschedule_appointment", {"appointment_id": first["appointment_id"], "slot": slot(2)})
    assert result["ok"]
    assert actions.execute("call-b", "book_appointment", booking())["ok"]
    with store.connect() as db:
        assert db.execute("SELECT slot FROM appointments WHERE id=?", (first["appointment_id"],)).fetchone()[0] == slot(2)


def test_conflicting_bookings_do_not_double_book(actions, store):
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda call: actions.execute(call, "book_appointment", booking()), ["call-a", "call-b"]))
    assert sum(result["ok"] for result in results) == 1
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM appointments").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == 2


def test_conflicting_reschedule_preserves_original(actions, store):
    a = actions.execute("call-a", "book_appointment", booking())
    actions.execute("call-b", "book_appointment", booking(slot=slot(2)))
    assert not actions.execute("call-a", "reschedule_appointment", {"appointment_id": a["appointment_id"], "slot": slot(2)})["ok"]
    with store.connect() as db:
        assert db.execute("SELECT slot FROM appointments WHERE id=?", (a["appointment_id"],)).fetchone()[0] == slot()


@pytest.mark.parametrize("args", [booking(slot="yesterday"), booking(slot="2020-01-01T14:00"),
    booking(slot=slot(hour=18)), booking(slot="2030-02-30T14:00"), booking(customer=""),
    booking(service="surgery"), booking(extra="injection"), booking(slot="2030-01-01T14:00+00:00")])
def test_invalid_bookings_do_not_mutate(actions, store, args):
    assert not actions.execute("call-a", "book_appointment", args)["ok"]
    assert store.actions("call-a") == []


@pytest.mark.parametrize("order_id,status", [("ORD-1042", "in_transit"), ("ORD-1008", "delivered"), ("ORD-1099", "processing")])
def test_seeded_order_lookup(actions, order_id, status):
    result = actions.execute("call-a", "order_status", {"order_id": order_id})
    assert result["ok"] and result["status"] == status


@pytest.mark.parametrize("order_id", ["ORD-9999", "invalid", "ORD-1042' OR 1=1 --"])
def test_unknown_and_invalid_orders(actions, order_id):
    assert not actions.execute("call-a", "order_status", {"order_id": order_id})["ok"]


def test_refund_triage_is_pending_and_deduplicates_across_calls(actions, store):
    result = actions.execute("call-a", "triage_refund", {"order_id": "ORD-1008", "reason": "arrived damaged"})
    repeat = actions.execute("call-b", "triage_refund", {"order_id": "ORD-1008", "reason": "broken item"})
    assert result["status"] == "pending_review"
    assert repeat["ticket_id"] == result["ticket_id"]
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM refunds").fetchone()[0] == 1
        assert db.execute("SELECT total FROM orders WHERE id='ORD-1008'").fetchone()[0] == 49


def test_unknown_tool(actions):
    assert actions.execute("call-a", "delete_database", {}) == {"ok": False, "error": "Unknown tool"}


def test_transfer_summary_has_reason_and_committed_actions(actions, store):
    actions.execute("call-a", "order_status", {"order_id": "ORD-1042"})
    result = actions.execute("call-a", "warm_transfer", {"reason": "Urgent damaged delivery", "urgency": "urgent"})
    assert result["reasonCode"] == "live-agent-handoff"
    summary = store.summary("call-a")
    assert summary["transfer"]["urgency"] == "urgent"
    assert len(summary["actions"]) == 2
    assert summary["next_step"] == "Human agent review"
