from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

from backend.main import create_app
from backend.tools import ActionEngine
from conftest import new_session


def test_health(client):
    assert client.get('/api/health').json()["engine"] == "demo"


@pytest.mark.parametrize("method", ["get", "post"])
def test_genuine_twiml(client, method):
    response = getattr(client, method)('/twiml/voice')
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")
    root = ET.fromstring(response.text)
    assert root.tag == "Response"
    connect = root.find('Connect')
    assert connect.attrib["action"] == 'https://relay.example/twiml/relay-ended'
    relay = connect.find('ConversationRelay')
    assert relay.attrib["url"] == 'wss://relay.example/ws/relay'
    assert relay.attrib["dtmfDetection"] == 'true'
    assert relay.attrib["interruptible"] == 'any'


def test_signed_webhook_and_tampering(settings):
    settings.twilio_auth_token = "secret"
    with TestClient(create_app(settings)) as client:
        form = {"CallSid": "CA123", "From": "+15555550123"}
        signature = RequestValidator("secret").compute_signature('https://relay.example/twiml/voice', form)
        assert client.post('/twiml/voice', data=form, headers={"X-Twilio-Signature": signature}).status_code == 200
        assert client.post('/twiml/voice', data={**form, "From": "spoofed"}, headers={"X-Twilio-Signature": signature}).status_code == 403
        assert client.post('/twiml/voice', data=form).status_code == 403


def test_call_records_require_scoped_token_or_operator(client):
    a, b = new_session(client), new_session(client)
    path = f"/api/calls/{a['call_id']}"
    assert client.get(path).status_code == 403
    assert client.get(path, params={"token": b["token"]}).status_code == 403
    assert client.get(path, params={"token": a["token"]}).status_code == 200
    assert client.get(path, headers={"Authorization": "Bearer test-operator"}).status_code == 200
    assert "token" not in client.get(path, params={"token": a["token"]}).json()
    assert client.get('/api/calls/nonexistent').status_code == 404


def test_invalid_feed_token_rejected(client):
    session = new_session(client)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/events/{session['call_id']}?token=wrong"):
            pass


def test_transfer_callback_dials_configured_number_with_summary_whisper(settings):
    settings.transfer_number = "+15555550123"
    app = create_app(settings)
    store = app.state.store
    store.create_call("CA-original", "VX-test", "+15555550001", "twilio")
    ActionEngine(store).execute("CA-original", "warm_transfer", {"reason": "urgent order issue", "urgency": "urgent"})
    with TestClient(app) as client:
        result = ET.fromstring(client.post('/twiml/relay-ended', data={"CallSid": "CA-original"}).text)
        number = result.find('Dial/Number')
        assert number.text == settings.transfer_number
        assert number.attrib["url"] == "https://relay.example/twiml/whisper?call_id=CA-original"
        whisper = client.post('/twiml/whisper?call_id=CA-original').text
        assert "urgent order issue" in whisper
        assert store.call("CA-original")["status"] == "transferring"
        client.post('/twiml/transfer-ended', data={"CallSid": "CA-original", "DialCallStatus": "completed"})
        assert store.call("CA-original")["status"] == "transferred"


def test_callback_ignores_forged_handoff_data(client):
    result = ET.fromstring(client.post('/twiml/relay-ended', data={"CallSid": "unknown", "HandoffData": '{"reasonCode":"live-agent-handoff"}'}).text)
    assert result.find('Dial') is None and result.find('Hangup') is not None


def test_unconfigured_handoff_does_not_claim_a_connection(client, app):
    app.state.store.create_call("CA-no-agent", "VX", "Guest", "twilio")
    ActionEngine(app.state.store).execute("CA-no-agent", "warm_transfer", {"reason": "human please"})
    response = client.post('/twiml/relay-ended', data={"CallSid": "CA-no-agent"})
    assert "not been configured" in response.text
    assert ET.fromstring(response.text).find('Dial') is None


@pytest.mark.parametrize("dial_status", ["no-answer", "busy", "failed"])
def test_failed_transfers_leave_follow_up_record(client, app, dial_status):
    app.state.store.create_call("CA-failed", "VX", "Guest", "twilio")
    result = client.post('/twiml/transfer-ended', data={"CallSid": "CA-failed", "DialCallStatus": dial_status})
    assert "could not be reached" in result.text
    assert app.state.store.call("CA-failed")["status"] == "transfer_failed"
