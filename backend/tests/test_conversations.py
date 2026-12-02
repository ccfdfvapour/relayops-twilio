from conftest import details, new_session, prompt, read_turn, relay_path, setup


def test_full_booking_reschedule_confirmation_flow(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        assert "name" in prompt(ws, "book a consultation tomorrow at 2 PM").lower()
        assert "confirm" in prompt(ws, "Alex Morgan").lower()
        assert not details(client, session)["actions"]
        assert "You're booked" in prompt(ws, "yes")
        first = details(client, session)["actions"][0]["result"]
        assert "confirm" in prompt(ws, "reschedule my appointment tomorrow at 3 PM").lower()
        assert "moved" in prompt(ws, "yes")
        second = details(client, session)["actions"][1]["result"]
        assert first["appointment_id"] == second["appointment_id"]
        assert second["slot"].endswith("15:00")


def test_complete_refund_flow_collects_order_reason_and_confirmation(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        assert "order number" in prompt(ws, "I need a refund")
        assert "went wrong" in prompt(ws, "ORD-1008")
        assert "confirm" in prompt(ws, "it arrived damaged")
        assert details(client, session)["actions"] == []
        assert "pending human review" in prompt(ws, "yes")
        assert details(client, session)["summary"]["actions"][0]["status"] == "pending_review"


def test_booking_with_all_details_and_cancel_never_commits(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        assert "confirm" in prompt(ws, "Book a consultation tomorrow at 2 PM for Alex Morgan")
        assert "Cancelled" in prompt(ws, "cancel")
        prompt(ws, "yes")
        assert details(client, session)["actions"] == []


def test_refund_after_order_lookup_uses_order_context(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        assert "delivered" in prompt(ws, "Where is my order ORD-1008?")
        assert "confirm" in prompt(ws, "refund because the item is broken")
        prompt(ws, "yes")
        assert details(client, session)["actions"][-1]["result"]["order_id"] == "ORD-1008"


def test_unknown_order_does_not_invent_success(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        assert "not found" in prompt(ws, "order ORD-9999")
        assert details(client, session)["actions"][0]["result"]["ok"] is False


def test_spoken_confirmation_punctuation_is_accepted(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        prompt(ws, "refund ORD-1008 because damaged item")
        assert "pending human review" in prompt(ws, "Yes, please!")
