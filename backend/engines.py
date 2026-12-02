"""Two interchangeable engines: deterministic zero-key conversations and streamed LLM tool calls."""
import asyncio
import json
import re
from datetime import datetime, timedelta

import httpx

from .tools import TOOL_SCHEMAS

YES = {"yes", "yes please", "confirm", "confirmed", "go ahead", "do it", "sure", "okay", "ok"}
NO = {"no", "no thanks", "cancel", "never mind", "nevermind"}
MUTATIONS = {"book_appointment", "reschedule_appointment", "triage_refund"}
END_PHRASES = {"bye", "goodbye", "end call", "hang up", "that's all", "thank you goodbye"}


def normalized(text):
    return re.sub(r"\s+", " ", text.lower().strip().rstrip(".!?").replace(",", " ")).strip()


def describe_result(name, result):
    if result.get("confirmation_required"):
        return result["message"]
    if not result.get("ok"):
        return result.get("error", "That action could not be completed.")
    if name == "book_appointment":
        return f"You're booked! Your {result['service']} is confirmed for {result['slot'].replace('T', ' at ')}. Your reference is {result['appointment_id']}. What else can I help with?"
    if name == "reschedule_appointment":
        return f"Your appointment {result['appointment_id']} has been moved to {result['slot'].replace('T', ' at ')}. The change is saved."
    if name == "order_status":
        return f"Order {result['id']} is {result['status'].replace('_', ' ')}. {result['eta']}. The total is ${result['total']:.2f}. Would you like help with a refund review?"
    if name == "triage_refund":
        return f"Your refund review ticket is {result['ticket_id']} for {result['order_id']}. It is pending human review; no money has been issued. A specialist will review eligibility."
    return "I have prepared your call summary and requested a human handoff. Your agent will have the context, so you won't need to repeat yourself."


def confirmation_message(name, args):
    if name == "book_appointment":
        detail = f"book a {args['service']} for {args['customer']} on {args['slot'].replace('T', ' at ')}"
    elif name == "reschedule_appointment":
        detail = f"move {args['appointment_id']} to {args['slot'].replace('T', ' at ')}"
    else:
        detail = f"submit a refund review for {args['order_id']} because: {args['reason']}"
    return f"Please confirm: {detail}. Say yes to save, or cancel."


def parse_slot(text):
    iso = re.search(r"\b(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})\b", text, re.I)
    if iso:
        return f"{iso[1]}T{iso[2]}"
    lower = text.lower()
    date = datetime.now().replace(second=0, microsecond=0)
    if "tomorrow" in lower:
        date += timedelta(days=1)
    elif "today" not in lower:
        found = False
        for day, name in enumerate(["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]):
            if name in lower:
                date += timedelta(days=(day - date.weekday()) % 7 or 7)
                found = True
                break
        if not found:
            return None
    time = re.search(r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(am|pm)\b", lower)
    if time:
        hour = int(time[1]) % 12 + (12 if time[3] == "pm" else 0)
        return date.replace(hour=hour, minute=int(time[2] or 0)).strftime("%Y-%m-%dT%H:%M")
    time = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", lower)
    if time:
        return date.replace(hour=int(time[1]), minute=int(time[2])).strftime("%Y-%m-%dT%H:%M")
    return None


class DemoEngine:
    def __init__(self, delay=0.025):
        self.delay = delay

    async def stream(self, prompt, history, context, invoke):
        response = await self.respond(prompt, context, invoke)
        for part in re.findall(r"\S+\s*", response):
            yield part
            await asyncio.sleep(self.delay)

    async def respond(self, text, context, invoke):
        lower = normalized(text)
        if lower in NO:
            context.pop("pending", None)
            context.pop("draft", None)
            return "Cancelled. No new action was saved. How else can I help?"
        if lower in YES and context.get("pending"):
            pending = context["pending"]
            result = await invoke(pending["tool"], pending["arguments"])
            return describe_result(pending["tool"], result)
        if re.search(r"\b(human|agent|person|urgent|manager|emergency)\b", lower):
            context["intent"] = "human_handoff"
            result = await invoke("warm_transfer", {"reason": text, "urgency": "urgent" if re.search(r"urgent|emergency", lower) else "normal"})
            return describe_result("warm_transfer", result)
        if lower in END_PHRASES:
            context["end"] = "completed"
            return "Thanks for calling RelayOps. Your actions and call summary are saved. Goodbye!"
        order_match = re.search(r"\b(?:ord[\s-]?)?(\d{4,8})\b", lower)
        # Calendar years are not silently interpreted as order numbers.
        if order_match and not re.search(r"\d{4}-\d{2}-\d{2}", lower):
            context["order_id"] = "ORD-" + order_match[1]
        name = re.search(r"(?:my name is|name is|for|i am|i'm)\s+([a-z][a-z'\-]+(?:\s+[a-z][a-z'\-]+){0,2})", text, re.I)
        if name and not any(word in name[1].lower().split() for word in ("a", "an", "tomorrow", "refund", "order", "appointment", "the", "at")):
            context["customer"] = re.split(r"\s+(?:on|at|tomorrow)\b", name[1], flags=re.I)[0].strip().title()
        draft = context.get("draft", {})
        if "refund" in lower or draft.get("tool") == "triage_refund":
            context["intent"] = "refund_review"
            context["draft"] = {"tool": "triage_refund"}
            if not context.get("order_id"):
                return "What is your order number? You can try ORD-1008 in this demo."
            reason = re.search(r"(?:because|reason[: ]+|it (?:was|is|arrived))\s*(.+)", text, re.I)
            if reason:
                context["refund_reason"] = reason[1].strip()
            elif "refund" not in lower and not order_match:
                context["refund_reason"] = text
            if not context.get("refund_reason"):
                return "What went wrong with the order? For example, say it arrived damaged."
            args = {"order_id": context["order_id"], "reason": context["refund_reason"]}
            return describe_result("triage_refund", await invoke("triage_refund", args))
        if re.search(r"\b(order|tracking|delivery|package|status)\b", lower) or draft.get("tool") == "order_status":
            context["intent"] = "order_status"
            if not context.get("order_id"):
                context["draft"] = {"tool": "order_status"}
                return "Which order should I look up? Try ORD-1042, ORD-1008, or ORD-1099."
            context.pop("draft", None)
            return describe_result("order_status", await invoke("order_status", {"order_id": context["order_id"]}))
        reschedule = bool(re.search(r"reschedule|move.*appointment|change.*appointment", lower)) or draft.get("tool") == "reschedule_appointment"
        if reschedule or re.search(r"\b(book|booking|appointment|consultation|repair|pickup)\b", lower) or draft.get("tool") == "book_appointment":
            tool = "reschedule_appointment" if reschedule else "book_appointment"
            context["intent"] = "reschedule" if reschedule else "appointment"
            if draft.get("tool") != tool:
                draft = {"tool": tool}
            context["draft"] = draft
            slot = parse_slot(text)
            if slot:
                draft["slot"] = slot
            if reschedule:
                ref = re.search(r"APT-[a-f0-9]{8}", text, re.I)
                appointment = ref[0].upper() if ref else context.get("appointment_id")
                if not appointment:
                    return "Please book an appointment in this call first, or provide its APT reference."
                draft["appointment_id"] = appointment
            else:
                service = next((s for s in ["repair", "pickup", "consultation"] if s in lower), draft.get("service", "consultation"))
                draft["service"] = service
                if not context.get("customer"):
                    # A bare name is accepted only while actively collecting a name.
                    if draft.get("awaiting_name") and re.fullmatch(r"[A-Za-z'\-]+(?: [A-Za-z'\-]+){0,3}", text.strip()):
                        context["customer"] = text.strip().title()
                    else:
                        draft["awaiting_name"] = True
                        return "What name should I put on the appointment?"
                draft["customer"] = context["customer"]
            if not draft.get("slot"):
                return "What day and time works for you? Try tomorrow at 2 PM, or a future YYYY-MM-DDTHH:MM. Hours are 9 AM to 5 PM, server local time."
            args = {k: v for k, v in draft.items() if k not in {"tool", "awaiting_name"}}
            return describe_result(tool, await invoke(tool, args))
        if context.get("pending"):
            return "There is an action waiting for your confirmation. Say yes to save it or cancel to discard it."
        if lower in {"thanks", "thank you"}:
            return "You're welcome! Can I help with anything else? Say goodbye when you're finished."
        return "I can book or reschedule appointments, check an order, request a refund review, or connect you with a human. What would you like to do?"


SYSTEM = """You are RelayOps, a concise voice concierge for a synthetic demo merchant.
Use the supplied tools for every fact lookup or action. Never invent success, IDs, order data or refund approval.
Collect missing arguments. Appointment times use server local time, future YYYY-MM-DDTHH:MM, hours 09:00-17:00.
Call mutation tools to propose actions; the server requires explicit caller confirmation before commit.
When confirmation_required is returned, read its message and wait. Never ask for card data.
Refunds create review tickets only. Human requests must call warm_transfer. Be brief and conversational.
"""


class OpenAIEngine:
    def __init__(self, settings, client=None):
        self.settings = settings
        self.client = client

    async def stream(self, prompt, history, context, invoke):
        if normalized(prompt) in YES | NO and context.get("pending"):
            async for token in DemoEngine(0).stream(prompt, history, context, invoke):
                yield token
            return
        messages = [{"role": "system", "content": SYSTEM + "\nContext: " + json.dumps(context) + "\nCurrent local time: " + datetime.now().isoformat(timespec="minutes")}, *history]
        own_client = self.client is None
        client = self.client or httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10))
        try:
            for _ in range(4):
                calls = {}
                content = ""
                completed = False
                async with client.stream("POST", self.settings.llm_base_url.rstrip("/") + "/chat/completions",
                                         headers={"Authorization": "Bearer " + self.settings.llm_api_key},
                                         json={"model": self.settings.llm_model, "stream": True, "messages": messages,
                                               "tools": TOOL_SCHEMAS, "tool_choice": "auto", "max_tokens": 500}) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            completed = True
                            break
                        event = json.loads(raw)
                        if event.get("error"):
                            raise RuntimeError("Provider reported an error")
                        for choice in event.get("choices", []):
                            if choice.get("index", 0) != 0:
                                continue
                            completed = completed or bool(choice.get("finish_reason"))
                            delta = choice.get("delta", {})
                            if delta.get("content"):
                                content += delta["content"]
                                yield delta["content"]
                            for item in delta.get("tool_calls", []):
                                entry = calls.setdefault(item["index"], {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                                entry["id"] += item.get("id", "")
                                for key in ("name", "arguments"):
                                    entry["function"][key] += item.get("function", {}).get(key, "")
                if not completed:
                    raise RuntimeError("Provider stream ended prematurely")
                if not calls:
                    if not content:
                        yield "I didn't get a response. Please try again."
                    return
                ordered = [calls[key] for key in sorted(calls)]
                messages.append({"role": "assistant", "content": content or None, "tool_calls": ordered})
                for call in ordered:
                    try:
                        args = json.loads(call["function"]["arguments"])
                    except (ValueError, TypeError):
                        result = {"ok": False, "error": "Malformed tool arguments"}
                    else:
                        result = await invoke(call["function"]["name"], args)
                    messages.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result)})
                    if result.get("confirmation_required") or context.get("end"):
                        yield describe_result(call["function"]["name"], result)
                        return
            yield "I reached my action limit. Please restate the request or ask for a human."
        finally:
            if own_client:
                await client.aclose()
