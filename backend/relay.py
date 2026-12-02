import asyncio
import contextlib
import json
import time
import uuid

import anyio
import httpx
from fastapi import WebSocket, WebSocketDisconnect

from .engines import DemoEngine, END_PHRASES, MUTATIONS, YES, confirmation_message, normalized
from .tools import MODELS
from pydantic import ValidationError

GREETING = "Hi, you're through to RelayOps. I'm your AI concierge. I can help with appointments, orders, refunds, or a human handoff. How can I help?"
DTMF = {"1": "book an appointment", "2": "order status", "3": "request a refund", "0": "I need a human agent", "#": "goodbye"}


class RelaySession:
    def __init__(self, ws: WebSocket, store, actions, engine, demo_call=None, active_calls=None):
        self.ws, self.store, self.actions, self.engine = ws, store, actions, engine
        self.demo_call = demo_call
        self.call_id = None
        self.context = {}
        self.history = []
        self.task = None
        self.turn_id = None
        self.assistant = None
        self.ended = False
        self.active_calls = active_calls if active_calls is not None else set()

    def event(self, kind, **data):
        if self.call_id:
            return self.store.event(self.call_id, kind, data)

    def save(self):
        if self.call_id:
            self.store.update(self.call_id, context=self.context)
            self.store.summary(self.call_id)

    async def cancel(self, heard=None):
        if self.task and not self.task.done():
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
        if heard is not None and self.assistant:
            # Twilio reports the actual played prefix. Never retain unspoken model text.
            generated = self.assistant["content"]
            prefix = heard if generated.startswith(heard) else ""
            self.assistant["content"] = prefix
            self.event("interrupt", turn_id=self.turn_id, heard=prefix)
        self.save()

    async def invoke(self, name, arguments, prompt):
        if self.context.get("end"):
            return {"ok": False, "error": "The call is ending"}
        try:
            args = MODELS[name].model_validate(arguments).model_dump()
        except (KeyError, ValidationError, TypeError) as exc:
            result = {"ok": False, "error": "Invalid tool or arguments: " + str(exc)}
            self.event("tool", tool=name, arguments=arguments, result=result)
            return result
        self.context["intent"] = {"book_appointment": "appointment", "reschedule_appointment": "reschedule",
                                  "order_status": "order_status", "triage_refund": "refund_review", "warm_transfer": "human_handoff"}[name]
        if args.get("customer"):
            self.context["customer"] = args["customer"]
        if args.get("order_id"):
            self.context["order_id"] = args["order_id"]
        pending = self.context.get("pending")
        if name in MUTATIONS and not (normalized(prompt) in YES and pending == {"tool": name, "arguments": args}):
            self.context["pending"] = {"tool": name, "arguments": args}
            result = {"ok": False, "confirmation_required": True, "message": confirmation_message(name, args)}
            self.event("tool", tool=name, arguments=args, result=result)
            self.save()
            return result
        result = self.actions.execute(self.call_id, name, args, request_id=self.turn_id or "")
        self.event("tool", tool=name, arguments=args, result=result)
        if result.get("ok"):
            self.context["last_tool_result"] = {"tool": name, **result}
            if name in MUTATIONS:
                self.context.pop("pending", None)
                self.context.pop("draft", None)
            if name == "book_appointment":
                self.context["appointment_id"] = result["appointment_id"]
            if name == "warm_transfer":
                self.context["end"] = "transfer_requested"
        self.save()
        return result

    async def respond(self, prompt=None):
        started = time.perf_counter()
        first = True
        turn_id = uuid.uuid4().hex[:12]
        self.turn_id = turn_id
        assistant = {"role": "assistant", "content": ""}
        self.assistant = assistant
        # History passed to the engine excludes its currently-being-generated reply.
        history = [dict(m) for m in self.history]
        self.history.append(assistant)
        self.event("turn_started", turn_id=turn_id)

        async def send_token(token, last=False):
            nonlocal first
            if first and token:
                self.event("latency", turn_id=turn_id, ttft_ms=round((time.perf_counter() - started) * 1000, 1))
                first = False
            await self.ws.send_json({"type": "text", "token": token, "last": last, "interruptible": True, "preemptible": True})
            assistant["content"] += token
            self.event("token", turn_id=turn_id, token=token, last=last)

        try:
            if prompt is None:
                async def greeting():
                    yield GREETING
                stream = greeting()
            else:
                # Call lifecycle must work even when an optional model is unavailable or disobedient.
                responder = DemoEngine(0) if normalized(prompt) in END_PHRASES else self.engine
                stream = responder.stream(prompt, history, self.context,
                                          lambda name, args: self.invoke(name, args, prompt))
            try:
                async for token in stream:
                    await send_token(token)
            except (httpx.HTTPError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                self.event("engine_fallback", reason=type(exc).__name__, message="Provider unavailable; using zero-key engine")
                # Do not replay a possibly committed operation after a failed provider stream.
                if assistant["content"] or self.context.get("end"):
                    await send_token(" The provider connection was interrupted. Your saved actions remain in the call card. Please repeat your question.")
                else:
                    async for token in DemoEngine(0.01).stream(prompt or "help", history, self.context,
                                                              lambda name, args: self.invoke(name, args, prompt or "")):
                        await send_token(token)
            await send_token("", last=True)
            self.event("turn_finished", turn_id=turn_id)
            if self.context.get("end"):
                self.ended = True
                self.store.update(self.call_id, status=self.context["end"])
                summary = self.store.summary(self.call_id)
                handoff = {"reasonCode": "live-agent-handoff" if self.context["end"] == "transfer_requested" else "completed",
                           "call_id": self.call_id, "summary": summary}
                await self.ws.send_json({"type": "end", "handoffData": json.dumps(handoff)})
                self.event("ended", status=self.context["end"], summary=summary)
        except asyncio.CancelledError:
            self.event("turn_cancelled", turn_id=turn_id)
            raise
        finally:
            if assistant["content"]:
                self.event("transcript", role="assistant", text=assistant["content"], turn_id=turn_id)
            self.save()

    async def run(self):
        try:
            while True:
                try:
                    data = await self.ws.receive_json()
                except (ValueError, UnicodeDecodeError, KeyError):
                    self.event("protocol_error", message="Malformed JSON")
                    continue
                if not isinstance(data, dict):
                    self.event("protocol_error", message="Expected a JSON object")
                    continue
                kind = data.get("type")
                if self.ended:
                    continue
                if kind == "setup":
                    if self.call_id:
                        self.event("protocol_error", message="Duplicate setup ignored")
                        continue
                    call_id = data.get("callSid")
                    if not isinstance(call_id, str) or not 1 <= len(call_id) <= 100 or not isinstance(data.get("sessionId"), str):
                        await self.ws.close(1008, "setup requires callSid and sessionId")
                        return
                    if self.demo_call and (call_id != self.demo_call["id"] or data["sessionId"] != self.demo_call["session_id"]):
                        await self.ws.close(1008, "Call does not match demo session")
                        return
                    if call_id in self.active_calls:
                        await self.ws.close(1008, "Call already connected")
                        return
                    call = self.store.create_call(call_id, data["sessionId"], str(data.get("from", "Unknown"))[:100], "demo" if self.demo_call else "twilio")
                    reconnect = data.get("connectionType") == "reconnect"
                    if reconnect and call["session_id"] != data["sessionId"]:
                        await self.ws.close(1008, "Reconnect session mismatch")
                        return
                    if call["status"] not in {"active", "disconnected"}:
                        await self.ws.close(1008, "Call has already ended")
                        return
                    self.call_id = call_id
                    self.active_calls.add(call_id)
                    self.context = call["context"]
                    self.store.update(call_id, status="active", session_id=data["sessionId"])
                    if reconnect:
                        summary = self.store.summary(call_id)
                        self.history = [{"role": t["role"], "content": t["text"]} for t in summary["transcript"]]
                    self.event("setup", session_id=data["sessionId"], mode=call["mode"], reconnect=reconnect)
                    if not reconnect:
                        self.task = asyncio.create_task(self.respond())
                elif not self.call_id:
                    await self.ws.close(1008, "Send setup first")
                    return
                elif kind == "prompt":
                    text = data.get("voicePrompt")
                    if not isinstance(text, str) or len(text) > 4000 or type(data.get("last")) is not bool:
                        self.event("protocol_error", message="prompt requires voicePrompt up to 4000 chars and boolean last")
                        continue
                    if not data["last"]:
                        self.event("partial_prompt", text=text)
                        continue
                    if not text.strip():
                        continue
                    await self.cancel()
                    if normalized(text) not in YES and self.context.get("pending"):
                        # A later "yes" must never approve a proposal from an unrelated topic.
                        self.context.pop("pending", None)
                        self.event("proposal_superseded", message="New caller input replaced the pending proposal")
                    self.history.append({"role": "user", "content": text})
                    self.event("transcript", role="user", text=text)
                    self.task = asyncio.create_task(self.respond(text))
                elif kind == "interrupt":
                    heard = data.get("utteranceUntilInterrupt", "")
                    if not isinstance(heard, str):
                        self.event("protocol_error", message="interrupt utterance must be a string")
                        continue
                    await self.cancel(heard)
                elif kind == "dtmf":
                    digit = data.get("digit")
                    if not isinstance(digit, str) or digit not in "0123456789*#" or len(digit) != 1:
                        self.event("protocol_error", message="Invalid DTMF digit")
                        continue
                    await self.cancel("")
                    self.event("dtmf", digit=digit)
                    prompt = DTMF.get(digit, "help")
                    self.history.append({"role": "user", "content": prompt})
                    self.event("transcript", role="user", text=f"[DTMF {digit}] {prompt}")
                    self.task = asyncio.create_task(self.respond(prompt))
                elif kind == "error":
                    self.event("relay_error", description=str(data.get("description", "Unknown relay error"))[:2000])
                elif kind == "info":
                    self.event("relay_info", name=str(data.get("name", "info"))[:100])
                else:
                    self.event("protocol_error", message=f"Unsupported message type: {str(kind)[:80]}")
        except WebSocketDisconnect:
            pass
        finally:
            # ASGI server shutdown can cancel the receive task too. Always finish child cleanup.
            with anyio.CancelScope(shield=True):
                await self.cancel()
                if self.call_id and not self.ended:
                    self.store.update(self.call_id, status="disconnected")
                    self.event("disconnected", message="Socket closed")
                    self.save()
                if self.call_id:
                    self.active_calls.discard(self.call_id)
