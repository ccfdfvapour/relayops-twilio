import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .store import Store, now


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Booking(Arguments):
    customer: str = Field(min_length=2, max_length=80)
    service: Literal["consultation", "repair", "pickup"] = "consultation"
    slot: str = Field(description="Local appointment time as YYYY-MM-DDTHH:MM; future, business hours 09-17")

    @field_validator("slot")
    @classmethod
    def validate_slot(cls, value):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", value):
            raise ValueError("Use YYYY-MM-DDTHH:MM")
        parsed = datetime.fromisoformat(value)
        if parsed <= datetime.now() or not 9 <= parsed.hour < 17:
            raise ValueError("Choose a future slot between 09:00 and 17:00 local time")
        return value


class Reschedule(Arguments):
    appointment_id: str = Field(min_length=1, max_length=40)
    slot: str
    _slot = field_validator("slot")(Booking.validate_slot.__func__)


class Order(Arguments):
    order_id: str = Field(pattern=r"^ORD-\d{4,8}$")


class Refund(Order):
    reason: str = Field(min_length=3, max_length=500)


class Transfer(Arguments):
    reason: str = Field(min_length=3, max_length=500)
    urgency: Literal["normal", "urgent"] = "normal"


MODELS = {"book_appointment": Booking, "reschedule_appointment": Reschedule,
          "order_status": Order, "triage_refund": Refund, "warm_transfer": Transfer}
DESCRIPTIONS = {
    "book_appointment": "Commit a confirmed appointment after collecting customer, service, and future local slot.",
    "reschedule_appointment": "Move an appointment belonging to this call to a future local slot.",
    "order_status": "Look up an order in the synthetic merchant database.",
    "triage_refund": "Create a refund review ticket. Never issues money or guarantees approval.",
    "warm_transfer": "Request a live human with a structured summary. This ends the AI session.",
}
TOOL_SCHEMAS = [{"type": "function", "function": {"name": name, "description": DESCRIPTIONS[name],
                "parameters": model.model_json_schema()}} for name, model in MODELS.items()]


class ActionEngine:
    def __init__(self, store: Store):
        self.store = store

    def execute(self, call_id, name, arguments, request_id=""):
        if name not in MODELS:
            return {"ok": False, "error": "Unknown tool"}
        try:
            args = MODELS[name].model_validate(arguments).model_dump()
        except ValidationError as exc:
            return {"ok": False, "error": str(exc)}
        raw = json.dumps(args, sort_keys=True)
        key = hashlib.sha256(f"{call_id}:{name}:{request_id}:{raw}".encode()).hexdigest()[:24]
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cached = db.execute("SELECT result FROM actions WHERE id=?", (key,)).fetchone()
            if cached:
                return {**json.loads(cached[0]), "replayed": True}
            try:
                result = self._run(db, call_id, name, args)
            except sqlite3.IntegrityError:
                result = {"ok": False, "error": "That slot is already booked. Please choose another time."}
            db.execute("INSERT INTO actions VALUES (?,?,?,?,?,?)", (key, call_id, name, raw, json.dumps(result), now()))
        return result

    def _run(self, db, call_id, name, args):
        if name == "book_appointment":
            ref = "APT-" + uuid.uuid4().hex[:8].upper()
            db.execute("INSERT INTO appointments(id,call_id,customer,service,slot) VALUES (?,?,?,?,?)",
                       (ref, call_id, args["customer"], args["service"], args["slot"]))
            return {"ok": True, "appointment_id": ref, **args, "status": "confirmed"}
        if name == "reschedule_appointment":
            updated = db.execute("UPDATE appointments SET slot=? WHERE id=? AND call_id=?",
                                 (args["slot"], args["appointment_id"], call_id))
            return {"ok": True, **args, "status": "rescheduled"} if updated.rowcount else {"ok": False, "error": "Appointment not found in this call"}
        if name in {"order_status", "triage_refund"}:
            order = db.execute("SELECT * FROM orders WHERE id=?", (args["order_id"],)).fetchone()
            if not order:
                return {"ok": False, "error": "Order not found. Try ORD-1042 or ORD-1008 in the demo."}
            if name == "order_status":
                return {"ok": True, **dict(order)}
            existing = db.execute("SELECT id,status FROM refunds WHERE order_id=?", (args["order_id"],)).fetchone()
            if existing:
                return {"ok": True, "ticket_id": existing["id"], "status": existing["status"], "order_id": args["order_id"], "existing": True}
            ref = "REF-" + uuid.uuid4().hex[:8].upper()
            db.execute("INSERT INTO refunds(id,order_id,call_id,reason) VALUES (?,?,?,?)", (ref, args["order_id"], call_id, args["reason"]))
            return {"ok": True, "ticket_id": ref, "order_id": args["order_id"], "status": "pending_review", "amount": order["total"]}
        return {"ok": True, "reasonCode": "live-agent-handoff", **args, "status": "handoff_requested"}
