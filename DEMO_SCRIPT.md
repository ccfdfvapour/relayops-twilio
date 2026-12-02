# RelayOps judge walkthrough

**Pitch:** “A caller should never have to choose between a fast answer and a finished task. RelayOps books, tracks, triages, and transfers, with the context already attached.”

Use the default zero-key engine. Start the app as described in `README.md`. Open localhost:8000 in Chrome/Edge. Keep the action trace and CRM card in view. Voice output is optional; text follows the same protocol. All order/customer data is synthetic.

## A three-minute demo

### 0:00 — Make a real connection

Click **Start demo call**. The connection card changes to Connected, the timer starts, the assistant greets you, and first-token latency is measured. Show the **Protocol** tab: the greeting is a streamed ConversationRelay response. Switch back to **Live transcript**.

Explain: “This browser is standing in for Twilio’s speech layer. The call goes straight to the same `/ws/relay` handler our phone number uses.”

### 0:20 — Turn a request into a saved appointment

Say or type:

> Book a consultation tomorrow at 2 PM for Alex Morgan.

The trace shows a proposal waiting for confirmation. No appointment has been committed yet. Say **yes**. The trace gains a completed booking, the assistant reads an `APT-...` reference, and the CRM card updates. The database persists the appointment across backend restarts.

If that slot is occupied from an earlier demo, use tomorrow at 11 AM or a future ISO timestamp instead. All demo calls share a real calendar.

### 0:50 — Reschedule without starting over

In the same call:

> Reschedule my appointment tomorrow at 3 PM.

Say **yes**. The same appointment reference moves to the new slot. Open **Execution details** to show actual arguments and SQLite-backed results.

### 1:10 — Interrupt, don’t wait

Ask:

> What is the status of order ORD-1042?

While the reply is streaming or speaking, click **Barge-in interrupt** or press **Esc**. The old reply stops. Click the microphone to make a spoken interruption, or type the next request. The transcript marks the interrupted reply; only the played speech remains in conversation context. A committed lookup or action still appears in the trace.

If voice output is muted, the heard prefix is empty; this intentionally represents no speech having been heard. A text reply can still be read in the protocol/event trace.

### 1:35 — Triage a refund responsibly

> Request a refund for ORD-1008 because it arrived damaged.

Say **yes**. A real `REF-...` ticket appears with **pending_review**. Point out that the assistant does not claim money was returned. Repeating this scenario returns the existing review ticket for that order.

### 2:00 — Prove keypad parity

Open **DTMF keypad**. Press **2** for order help, then type/say **ORD-1042** if prompted. The event log shows a documented `dtmf` frame. The keypad also maps 1 → appointment, 3 → refund, 0 → human, # → goodbye.

### 2:20 — Make a handoff with context

Say:

> I urgently need a human agent.

Or press **0**. RelayOps saves the transfer request and emits an `end` frame whose `handoffData` is a JSON string containing the structured summary. The browser call ends and the CRM card keeps the request, actions, next step, and transcript. Click **Export call summary** to download the JSON.

Explain: “On a Twilio phone call, the Connect action callback dials our configured specialist. They hear a concise summary whisper before being bridged. The browser safely demonstrates the same transfer decision without dialing anyone.”

### 2:50 — Close with the implementation

Show the repository’s backend tests and successful frontend build. The zero-key engine supports the complete workflow without an LLM bill; an optional Chat Completions-compatible streaming adapter uses the same validated tools and server confirmation gate. The UI receives traces over a separate events socket, so telemetry never pollutes Twilio’s wire protocol.

## Optional real-phone segment

Complete the exact Console setup in `README.md`; set `TWILIO_AUTH_TOKEN`, `PUBLIC_BASE_URL`, and optionally `TRANSFER_NUMBER`. Start the server and HTTPS/WSS tunnel. Call your configured Twilio number and repeat the order scenario, interrupt verbally, then request a human. A funded/eligible Twilio account is required and normal calling/ConversationRelay charges apply.

With an agent destination configured, the caller hears a connection message, the specialist hears the reason and saved action statuses, then the bridge joins them. A busy/no-answer result is saved as a failed transfer with follow-up context. Without a destination, the phone flow clearly explains that the request was saved but no live number is configured.

## Fallbacks during judging

| Situation | Continue with |
| --- | --- |
| Microphone permission denied or unsupported browser | Type in the message field |
| Browser has no working TTS voice | Mute voice output; transcript and actions remain live |
| Optional provider is unavailable | Recorded provider-failure trace and deterministic zero-key fallback |
| Slot is already taken | Another future slot; this demonstrates the real calendar constraint |
| No phone credits or public tunnel | Entire browser workflow, including transfer decision and CRM export |
| Repeat refund demo | Existing review ticket, demonstrating deduplication |

## Validation scope

The automated suite uses real temporary SQLite databases and FastAPI WebSocket sessions, plus mocked provider SSE. Browser smoke checks exercise the built page, booking/confirmation/reschedule, order/refund, interrupts, keypad, handoff, and responsive layout. Actual microphone audio recognition, phone-carrier calls, a paid LLM response, and Docker runtime require their corresponding external service/runtime and are not implied by the local test results.
