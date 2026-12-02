import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app
from backend.store import Store
from backend.tools import ActionEngine


@pytest.fixture
def settings(tmp_path):
    return Settings(database_path=str(tmp_path / "test.sqlite3"), demo_token_delay=0,
                    public_base_url="https://relay.example", ops_token="test-operator")


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        yield client


@pytest.fixture
def store(tmp_path):
    result = Store(str(tmp_path / "tools.sqlite3"))
    result.create_call("call-a", "session-a", "Guest", "demo", "token-a")
    result.create_call("call-b", "session-b", "Guest", "demo", "token-b")
    return result


@pytest.fixture
def actions(store):
    return ActionEngine(store)


def new_session(client):
    return client.post("/api/demo/sessions").json()


def relay_path(session):
    return f"/ws/relay?call_id={session['call_id']}&token={session['token']}"


def setup(ws, session, **extra):
    ws.send_json({"type": "setup", "sessionId": session["session_id"], "callSid": session["call_id"],
                  "from": "Browser guest", "to": "RelayOps", "customParameters": {}, **extra})


def read_turn(ws):
    frames = []
    for _ in range(1500):
        frame = ws.receive_json()
        assert frame["type"] == "text", frame
        assert set(frame) <= {"type", "token", "last", "interruptible", "preemptible"}
        frames.append(frame)
        if frame.get("last"):
            return "".join(f["token"] for f in frames), frames
    raise AssertionError("Response never finished")


def prompt(ws, text):
    ws.send_json({"type": "prompt", "voicePrompt": text, "last": True, "lang": "en-US"})
    return read_turn(ws)[0]


def details(client, session):
    return client.get(f"/api/calls/{session['call_id']}", params={"token": session["token"]}).json()
