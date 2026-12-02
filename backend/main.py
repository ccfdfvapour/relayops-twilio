import asyncio
import re
import secrets
import uuid
from xml.etree.ElementTree import Element, SubElement, tostring

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from twilio.request_validator import RequestValidator

from .config import ROOT, Settings
from .engines import DemoEngine, OpenAIEngine
from .relay import RelaySession
from .store import Store
from .tools import ActionEngine


def xml(root):
    return Response(tostring(root, encoding="unicode"), media_type="application/xml")


def create_app(settings=None, engine=None):
    settings = settings or Settings.from_env()
    store = Store(settings.database_path)
    app = FastAPI(title="RelayOps", version="1.0.0")
    app.state.store = store
    app.state.settings = settings
    app.state.engine = engine or (OpenAIEngine(settings) if settings.engine == "openai" else DemoEngine(settings.demo_token_delay))
    actions = ActionEngine(store)
    active_calls = set()

    def url(path):
        return settings.public_base_url.rstrip("/") + path

    def authorize(call_id, token, authorization=""):
        call = store.call(call_id)
        if not call:
            raise HTTPException(404, "Call not found")
        if call["mode"] == "demo" and token and secrets.compare_digest(token, call["token"] or ""):
            return call
        if settings.ops_token and secrets.compare_digest(authorization, "Bearer " + settings.ops_token):
            return call
        raise HTTPException(403, "Valid call token or operator authorization required")

    async def verified_form(request):
        form = dict(await request.form()) if request.method == "POST" else dict(request.query_params)
        if settings.twilio_auth_token:
            target = url(request.url.path) + ("?" + request.url.query if request.url.query else "")
            signature = request.headers.get("x-twilio-signature", "")
            if not RequestValidator(settings.twilio_auth_token).validate(target, form if request.method == "POST" else {}, signature):
                raise HTTPException(403, "Invalid Twilio signature")
        return form

    @app.get("/api/health")
    async def health():
        return {"status": "ok", "engine": settings.engine, "twilio_configured": bool(settings.twilio_auth_token),
                "transfer_configured": bool(settings.transfer_number), "version": "1.0.0"}

    @app.post("/api/demo/sessions")
    async def demo_session():
        call_id = "DEMO-" + uuid.uuid4().hex
        token = secrets.token_urlsafe(32)
        session_id = "VX" + uuid.uuid4().hex
        store.create_call(call_id, session_id, "Browser guest", "demo", token)
        return {"call_id": call_id, "session_id": session_id, "token": token}

    @app.get("/api/calls/{call_id}")
    async def call_details(call_id: str, request: Request, token: str = ""):
        call = authorize(call_id, token, request.headers.get("authorization", ""))
        return {"call_id": call_id, "status": call["status"], "mode": call["mode"],
                "summary": store.summary(call_id), "actions": store.actions(call_id), "events": store.events(call_id)}

    @app.websocket("/ws/events/{call_id}")
    async def events_socket(ws: WebSocket, call_id: str, token: str = ""):
        try:
            authorize(call_id, token, ws.headers.get("authorization", ""))
        except HTTPException:
            await ws.close(1008)
            return
        await ws.accept()
        cursor = 0
        try:
            # Poll durable events, so reconnects can rebuild the full console without lost traces.
            while True:
                batch = store.events(call_id, cursor)
                for event in batch:
                    await ws.send_json(event)
                    cursor = event["id"]
                try:
                    await asyncio.wait_for(ws.receive_text(), timeout=0.1)
                except asyncio.TimeoutError:
                    continue
        except (WebSocketDisconnect, RuntimeError):
            pass

    @app.api_route("/twiml/voice", methods=["GET", "POST"])
    async def voice(request: Request):
        await verified_form(request)
        root = Element("Response")
        connect = SubElement(root, "Connect", action=url("/twiml/relay-ended"), method="POST")
        ws_url = url("/ws/relay").replace("https://", "wss://", 1)
        SubElement(connect, "ConversationRelay", url=ws_url, language="en-US", dtmfDetection="true",
                   interruptible="any", reportInputDuringAgentSpeech="any", partialPrompts="true",
                   applicationReconnect="true")
        return xml(root)

    @app.post("/twiml/relay-ended")
    async def relay_ended(request: Request):
        form = await verified_form(request)
        call = store.call(form.get("CallSid", ""))
        root = Element("Response")
        summary = store.summary(call["id"]) if call else None
        # HandoffData is informational. Routing uses committed server-side actions only.
        if summary and summary.get("transfer") and re.fullmatch(r"\+[1-9]\d{7,14}", settings.transfer_number):
            SubElement(root, "Say").text = "Connecting you to a specialist with your call summary."
            dial = SubElement(root, "Dial", timeout="25", action=url("/twiml/transfer-ended"), method="POST")
            SubElement(dial, "Number", url=url("/twiml/whisper?call_id=" + call["id"]), method="POST").text = settings.transfer_number
            store.update(call["id"], status="transferring")
        else:
            message = "Your human handoff request is saved. A transfer number has not been configured for this demo." if summary and summary.get("transfer") else "Thank you for calling RelayOps. Goodbye."
            SubElement(root, "Say").text = message
            SubElement(root, "Hangup")
        return xml(root)

    @app.post("/twiml/whisper")
    async def whisper(request: Request, call_id: str):
        await verified_form(request)
        call = store.call(call_id)
        root = Element("Response")
        if call:
            summary = store.summary(call_id)
            action_text = "; ".join(a["tool"].replace("_", " ") + ": " + (a.get("status") or a.get("error", "recorded")) for a in summary["actions"])
            reason = (summary.get("transfer") or {}).get("reason", summary["request"])
            SubElement(root, "Say").text = f"RelayOps handoff. Customer: {summary['customer']}. Request: {reason[:500]}. Actions: {action_text[:700]}. You will now be connected."
        return xml(root)

    @app.post("/twiml/transfer-ended")
    async def transfer_ended(request: Request):
        form = await verified_form(request)
        call_id = form.get("CallSid", "")
        if store.call(call_id):
            result = str(form.get("DialCallStatus", "unknown"))
            store.update(call_id, status="transferred" if result == "completed" else "transfer_failed")
            store.event(call_id, "transfer_result", {"status": result})
            store.summary(call_id)
        root = Element("Response")
        if form.get("DialCallStatus") != "completed":
            SubElement(root, "Say").text = "The specialist could not be reached. Your handoff request has been saved for follow-up."
        SubElement(root, "Hangup")
        return xml(root)

    @app.websocket("/ws/relay")
    async def relay_socket(ws: WebSocket, call_id: str = "", token: str = ""):
        demo_call = None
        if call_id or token:
            try:
                demo_call = authorize(call_id, token)
                if demo_call["mode"] != "demo":
                    raise HTTPException(403)
            except HTTPException:
                await ws.close(1008)
                return
        else:
            # No unsigned Twilio bypass, even in zero-key mode. Browser sessions use scoped tokens.
            target = url(ws.url.path) + ("?" + ws.url.query if ws.url.query else "")
            signature = ws.headers.get("x-twilio-signature", "")
            candidates = [target, target.replace("https://", "wss://", 1)]
            if not settings.twilio_auth_token or not any(RequestValidator(settings.twilio_auth_token).validate(candidate, {}, signature) for candidate in candidates):
                await ws.close(1008)
                return
        await ws.accept()
        session = RelaySession(ws, store, actions, app.state.engine, demo_call, active_calls)
        await session.run()

    dist = ROOT / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/")
        async def frontend():
            return FileResponse(dist / "index.html")

    return app


app = create_app()
