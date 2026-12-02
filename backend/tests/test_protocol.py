import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

from backend.main import create_app
from conftest import details, new_session, prompt, read_turn, relay_path, setup


def test_setup_and_exact_text_protocol(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session)
        greeting, frames = read_turn(ws)
        assert "AI concierge" in greeting
        assert all(f["last"] is False for f in frames[:-1])
        assert frames[-1]["last"] is True
        assert "in transit" in prompt(ws, "Check ORD-1042 order status")
    record = details(client, session)
    assert record["status"] == "disconnected"
    assert any(e["kind"] == "latency" and e["data"]["ttft_ms"] >= 0 for e in record["events"])


def test_partial_prompts_never_execute_actions(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        ws.send_json({"type": "prompt", "voicePrompt": "urgent human", "last": False})
        prompt(ws, "hello")
        result = details(client, session)
        assert not result["actions"]
        assert any(e["kind"] == "partial_prompt" for e in result["events"])


def test_end_contains_json_structured_handoff_data(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        assert "Goodbye" in prompt(ws, "goodbye")
        end = ws.receive_json()
        assert set(end) == {"type", "handoffData"} and end["type"] == "end"
        data = json.loads(end["handoffData"])
        assert data["reasonCode"] == "completed"
        assert data["summary"]["status"] == "completed"


@pytest.mark.parametrize("digit,expected", [("1", "name"), ("2", "order"), ("3", "order"), ("9", "book")])
def test_dtmf_navigation(client, digit, expected):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        ws.send_json({"type": "dtmf", "digit": digit})
        assert expected in read_turn(ws)[0].lower()


def test_dtmf_zero_transfers_with_live_summary(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        prompt(ws, "What is order ORD-1042 status?")
        ws.send_json({"type": "dtmf", "digit": "0"})
        assert "handoff" in read_turn(ws)[0]
        data = json.loads(ws.receive_json()["handoffData"])
        assert data["reasonCode"] == "live-agent-handoff"
        assert len(data["summary"]["actions"]) == 2


class InterruptEngine:
    def __init__(self):
        self.cancelled = False
        self.cancelled_event = asyncio.Event()
        self.history = None

    async def stream(self, text, history, context, invoke):
        if text == "first":
            try:
                yield "Old answer "
                await asyncio.sleep(30)
                yield "UNHEARD_STALE_TOKEN"
            finally:
                self.cancelled = True
                self.cancelled_event.set()
        else:
            self.history = history
            yield "Fresh answer."


def test_barge_in_cancels_generation_truncates_history_and_no_stale_tokens(settings):
    engine = InterruptEngine()
    app = create_app(settings, engine)
    with TestClient(app) as client:
        session = new_session(client)
        with client.websocket_connect(relay_path(session)) as ws:
            setup(ws, session); read_turn(ws)
            ws.send_json({"type": "prompt", "voicePrompt": "first", "last": True})
            assert ws.receive_json()["token"] == "Old answer "
            ws.send_json({"type": "interrupt", "utteranceUntilInterrupt": "Old ", "durationUntilInterruptMs": 200})
            assert prompt(ws, "second") == "Fresh answer."
            assert engine.cancelled
            assert engine.history[-2] == {"role": "assistant", "content": "Old "}
            record = details(client, session)
            assert record["summary"]["interruptions"] == 1
            assert record["summary"]["transcript"][-3]["text"] == "Old "
            assert not any("UNHEARD_STALE_TOKEN" in str(e) for e in record["events"])


def test_interrupt_after_generation_but_during_tts_trims_completed_reply(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session)
        greeting, _ = read_turn(ws)
        ws.send_json({"type": "interrupt", "utteranceUntilInterrupt": greeting[:12], "durationUntilInterruptMs": 100})
        prompt(ws, "hello")
        record = details(client, session)
        assert record["summary"]["transcript"][0]["text"] == greeting[:12]


def test_new_prompt_preempts_slow_turn(settings):
    engine = InterruptEngine()
    app = create_app(settings, engine)
    with TestClient(app) as client:
        session = new_session(client)
        with client.websocket_connect(relay_path(session)) as ws:
            setup(ws, session); read_turn(ws)
            ws.send_json({"type": "prompt", "voicePrompt": "first", "last": True})
            ws.receive_json()
            assert prompt(ws, "second") == "Fresh answer."
            assert engine.cancelled


def test_disconnect_cancels_inflight_generation(settings):
    engine = InterruptEngine()
    app = create_app(settings, engine)
    with TestClient(app) as client:
        session = new_session(client)
        with client.websocket_connect(relay_path(session)) as ws:
            setup(ws, session); read_turn(ws)
            ws.send_json({"type": "prompt", "voicePrompt": "first", "last": True})
            ws.receive_json()
        client.portal.call(asyncio.wait_for, engine.cancelled_event.wait(), 2)
        assert engine.cancelled
        assert details(client, session)["status"] == "disconnected"


def test_malformed_messages_and_relay_errors_are_logged_without_poisoning_call(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        for message in ['not json', '[]', '{"type":"mystery"}', '{"type":"prompt","last":"true"}',
                        '{"type":"dtmf","digit":"12"}', '{"type":"interrupt","utteranceUntilInterrupt":7}']:
            ws.send_text(message)
        ws.send_json({"type": "error", "description": "Twilio provider warning 64107"})
        ws.send_json({"type": "info", "name": "configUpdated"})
        assert "book" in prompt(ws, "help")
        events = details(client, session)["events"]
        assert sum(e["kind"] == "protocol_error" for e in events) == 6
        assert any(e["kind"] == "relay_error" for e in events)
        assert any(e["kind"] == "relay_info" for e in events)


def test_setup_required_before_prompt(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        ws.send_json({"type": "prompt", "voicePrompt": "hello", "last": True})
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 1008


def test_duplicate_setup_does_not_greet_twice(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        setup(ws, session)
        assert "in transit" in prompt(ws, "order ORD-1042")
        assert sum(e["kind"] == "setup" for e in details(client, session)["events"]) == 1


def test_reconnect_restores_conversation_context(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        prompt(ws, "order ORD-1042")
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session, connectionType="reconnect")
        assert "ORD-1042" in prompt(ws, "order status")


def test_demo_token_cannot_impersonate_another_call(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, {**session, "call_id": "OTHER"})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_unsigned_twilio_websocket_rejected(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect('/ws/relay'):
            pass


@pytest.mark.parametrize("scheme", ["https", "wss"])
def test_signed_twilio_socket_uses_same_protocol(settings, scheme):
    settings.twilio_auth_token = "twilio-test-secret"
    app = create_app(settings)
    signature = RequestValidator(settings.twilio_auth_token).compute_signature(f"{scheme}://relay.example/ws/relay", {})
    with TestClient(app) as client:
        with client.websocket_connect('/ws/relay', headers={"x-twilio-signature": signature}) as ws:
            setup(ws, {"call_id": "CA-test", "session_id": "VX-test"})
            read_turn(ws)
            assert "in transit" in prompt(ws, "order ORD-1042")
        assert app.state.store.call("CA-test")["mode"] == "twilio"


def test_live_events_feed_replays_durable_events(client):
    session = new_session(client)
    with client.websocket_connect(relay_path(session)) as ws:
        setup(ws, session); read_turn(ws)
        with client.websocket_connect(f"/ws/events/{session['call_id']}?token={session['token']}") as feed:
            assert feed.receive_json()["kind"] == "setup"


class FailingEngine:
    async def stream(self, prompt, history, context, invoke):
        raise RuntimeError("Provider timeout")
        yield  # pragma: no cover


def test_provider_failure_switches_to_demo_engine(settings):
    app = create_app(settings, FailingEngine())
    with TestClient(app) as client:
        session = new_session(client)
        with client.websocket_connect(relay_path(session)) as ws:
            setup(ws, session); read_turn(ws)
            assert "in transit" in prompt(ws, "order ORD-1042")
            assert any(e["kind"] == "engine_fallback" for e in details(client, session)["events"])


def test_end_call_is_deterministic_even_with_unavailable_llm(settings):
    app = create_app(settings, FailingEngine())
    with TestClient(app) as client:
        session = new_session(client)
        with client.websocket_connect(relay_path(session)) as ws:
            setup(ws, session); read_turn(ws)
            assert "Goodbye" in prompt(ws, "goodbye")
            assert ws.receive_json()["type"] == "end"
            assert not any(e["kind"] == "engine_fallback" for e in details(client, session)["events"])
