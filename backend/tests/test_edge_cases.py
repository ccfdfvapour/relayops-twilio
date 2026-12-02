from datetime import datetime, timedelta

import pytest
from starlette.websockets import WebSocketDisconnect

from backend.engines import parse_slot
from conftest import details, new_session, prompt, read_turn, relay_path, setup


def test_later_reschedule_can_return_to_a_previously_used_slot(actions, store):
    day = datetime.now() + timedelta(days=2)
    a, b = [day.replace(hour=h, minute=0).strftime("%Y-%m-%dT%H:%M") for h in [11, 14]]
    booking = actions.execute("call-a", "book_appointment", {"customer": "Alex Morgan", "slot": a}, request_id="turn-1")
    args = {"appointment_id": booking["appointment_id"], "slot": b}
    actions.execute("call-a", "reschedule_appointment", args, request_id="turn-2")
    actions.execute("call-a", "reschedule_appointment", {**args, "slot": a}, request_id="turn-3")
    result = actions.execute("call-a", "reschedule_appointment", args, request_id="turn-4")
    assert not result.get("replayed")
    assert actions.execute("call-a", "reschedule_appointment", args, request_id="turn-4")["replayed"]
    with store.connect() as db:
        assert db.execute("SELECT slot FROM appointments").fetchone()[0] == b


@pytest.mark.parametrize("text,hour", [("tomorrow at 2 PM", "14:00"), ("tomorrow 9 am", "09:00"),
    ("tomorrow 12 pm", "12:00"), ("Friday 10:30", "10:30"), ("2030-01-01T15:30", "15:30")])
def test_demo_time_parser(text, hour):
    assert parse_slot(text).endswith(hour)


@pytest.mark.parametrize("text", ["sometime", "at 2 PM", "tomorrow", "next month"])
def test_demo_does_not_invent_missing_dates_or_times(text):
    assert parse_slot(text) is None


def test_repeated_demo_socket_for_same_call_is_rejected(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        with client.websocket_connect(relay_path(session)) as duplicate:
            setup(duplicate, session)
            with pytest.raises(WebSocketDisconnect):
                duplicate.receive_json()


def test_completed_session_cannot_be_reused(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        prompt(ws, "goodbye"); ws.receive_json()
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session)
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    assert details(client, session)["status"] == "completed"


def test_changing_topic_invalidates_old_confirmation(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        prompt(ws, "Book a consultation tomorrow at 2 PM for Alex Morgan")
        prompt(ws, "What is the status of order ORD-1042?")
        prompt(ws, "yes")
        assert all(a["tool"] != "book_appointment" for a in details(client, session)["actions"])


def test_summary_retains_substantive_request_after_goodbye(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        prompt(ws, "refund ORD-1008 because damaged item")
        prompt(ws, "yes")
        prompt(ws, "goodbye"); ws.receive_json()
    result = details(client, session)["summary"]
    assert "damaged item" in result["request"]
    assert result["next_step"] == "Follow up on pending requests"


def test_oversized_and_blank_prompts_do_not_execute(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        ws.send_json({"type": "prompt", "voicePrompt": "urgent " * 1000, "last": True})
        ws.send_json({"type": "prompt", "voicePrompt": "  ", "last": True})
        prompt(ws, "hello")
        result = details(client, session)
        assert result["actions"] == []
        assert any(e["kind"] == "protocol_error" for e in result["events"])
