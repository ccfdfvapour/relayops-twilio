"""Small transactional SQLite store. All business mutations and audit records commit together."""
import json
import sqlite3
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS calls (
                    id TEXT PRIMARY KEY, session_id TEXT, caller TEXT, mode TEXT NOT NULL,
                    token TEXT, status TEXT NOT NULL DEFAULT 'active', created_at TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '{}', context TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, call_id TEXT NOT NULL REFERENCES calls(id),
                    kind TEXT NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS appointments (
                    id TEXT PRIMARY KEY, call_id TEXT NOT NULL REFERENCES calls(id),
                    customer TEXT NOT NULL, service TEXT NOT NULL, slot TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL DEFAULT 'confirmed'
                );
                CREATE TABLE IF NOT EXISTS orders (
                    id TEXT PRIMARY KEY, customer TEXT NOT NULL, status TEXT NOT NULL,
                    eta TEXT NOT NULL, total REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS refunds (
                    id TEXT PRIMARY KEY, order_id TEXT NOT NULL UNIQUE REFERENCES orders(id),
                    call_id TEXT NOT NULL REFERENCES calls(id), reason TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending_review'
                );
                CREATE TABLE IF NOT EXISTS actions (
                    id TEXT PRIMARY KEY, call_id TEXT NOT NULL REFERENCES calls(id),
                    tool TEXT NOT NULL, arguments TEXT NOT NULL, result TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS event_call ON events(call_id, id);
                CREATE INDEX IF NOT EXISTS action_call ON actions(call_id);
            """)
            db.executemany("INSERT OR IGNORE INTO orders VALUES (?, ?, ?, ?, ?)", [
                ("ORD-1042", "Alex Morgan", "in_transit", "Tomorrow, by 6 PM", 89.0),
                ("ORD-1008", "Alex Morgan", "delivered", "Delivered yesterday", 49.0),
                ("ORD-1099", "Alex Morgan", "processing", "Ships within 2 business days", 129.0),
            ])

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def call(self, call_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM calls WHERE id=?", (call_id,)).fetchone()
        if not row:
            return None
        value = dict(row)
        value["context"] = json.loads(value["context"])
        value["summary"] = json.loads(value["summary"])
        return value

    def create_call(self, call_id, session_id, caller, mode, token=None):
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO calls(id,session_id,caller,mode,token,created_at) VALUES (?,?,?,?,?,?)",
                       (call_id, session_id, caller, mode, token, now()))
        return self.call(call_id)

    def update(self, call_id, **fields):
        allowed = {"status", "summary", "context", "session_id"}
        if not fields or not fields.keys() <= allowed:
            raise ValueError("Invalid call update")
        with self.connect() as db:
            db.execute("UPDATE calls SET " + ",".join(f"{k}=?" for k in fields) + " WHERE id=?",
                       [json.dumps(v) if isinstance(v, dict) else v for v in fields.values()] + [call_id])

    def event(self, call_id, kind, data):
        stamp = now()
        with self.connect() as db:
            cursor = db.execute("INSERT INTO events(call_id,kind,data,created_at) VALUES (?,?,?,?)",
                                (call_id, kind, json.dumps(data), stamp))
            return {"id": cursor.lastrowid, "kind": kind, "data": data, "created_at": stamp}

    def events(self, call_id, after=0):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM events WHERE call_id=? AND id>? ORDER BY id", (call_id, after)).fetchall()
        return [{"id": r["id"], "kind": r["kind"], "data": json.loads(r["data"]),
                 "created_at": r["created_at"]} for r in rows]

    def actions(self, call_id):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM actions WHERE call_id=? ORDER BY created_at", (call_id,)).fetchall()
        return [{**dict(r), "arguments": json.loads(r["arguments"]), "result": json.loads(r["result"])} for r in rows]

    def summary(self, call_id):
        call = self.call(call_id)
        events = self.events(call_id)
        actions = self.actions(call_id)
        turns = [e["data"] for e in events if e["kind"] == "transcript"]
        interruptions = {e["data"].get("turn_id"): e["data"].get("heard", "")
                         for e in events if e["kind"] == "interrupt"}
        turns = [{**t, "text": interruptions.get(t.get("turn_id"), t["text"])}
                 if t["role"] == "assistant" else t for t in turns]
        transfer = next((a["result"] for a in reversed(actions) if a["tool"] == "warm_transfer" and a["result"].get("ok")), None)
        substantive = [t["text"] for t in turns if t["role"] == "user" and not re.fullmatch(
            r"(?:yes(?: please)?|confirm(?:ed)?|ok(?:ay)?|sure|go ahead|do it|no(?: thanks)?|cancel|goodbye|bye|thank you|thanks|hello|hi)[.!? ]*", t["text"], re.I)]
        summary = {
            "call_id": call_id, "caller": call["caller"], "status": call["status"],
            "intent": call["context"].get("intent", "general_support"),
            "customer": call["context"].get("customer", "Guest"),
            "request": substantive[-1] if substantive else "New call",
            "actions": [{"tool": a["tool"], **a["result"]} for a in actions],
            "next_step": "Human agent review" if transfer else "Awaiting caller confirmation" if call["context"].get("pending") else "Follow up on pending requests" if any(a["tool"] == "triage_refund" and a["result"].get("ok") for a in actions) else "No follow-up required",
            "transfer": transfer, "transcript": turns,
            "interruptions": sum(e["kind"] == "interrupt" for e in events),
        }
        self.update(call_id, summary=summary)
        return summary
