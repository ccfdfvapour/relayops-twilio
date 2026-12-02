# RelayOps

**Zero hold. Full context.** A real-time voice concierge that turns conversations into saved business actions, built for the Twilio Voice AI Hackathon, Voice AI Agent track (deadline in `SPEC.md`: January 25, 2027).

Book a consultation, move an appointment, track an order, request a refund review, or reach a human with the context already attached. The browser simulator works without Twilio credits or an LLM key, and uses the **same `/ws/relay` handler** as a genuine phone call.

## Run the zero-key demo

Requires Python 3.10+ and Node.js 20.19+ / 22+. Run commands from the workspace root. No `.env` is necessary for the browser demo.

**Windows PowerShell, ordinary user:** create the isolated Python environment:

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
```

Build the frontend:

```powershell
npm --prefix frontend ci
```

```powershell
npm --prefix frontend run build
```

Start the combined app, keeping this terminal open:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --ws-max-size 65536
```

Open **http://localhost:8000**. Start a call or click a scenario. Use **Start microphone** to speak, or type in the message box. The speaker button toggles TTS. **Barge-in interrupt** (or Esc) stops speech and generation. Open **DTMF keypad** to try a phone-style interaction. Say **yes** to confirm proposed mutations. End the call and export its JSON CRM card.

macOS/Linux: use `python3 -m venv .venv`, then `.venv/bin/python` instead of `.\.venv\Scripts\python.exe` for the Python commands above.

For frontend development, start the backend on port 8000, then run this in a second terminal:

```powershell
npm --prefix frontend run dev
```

Open http://localhost:5173. Vite proxies `/api`, `/twiml`, and both WebSockets to FastAPI. A production build is served by FastAPI at `/`; restart FastAPI after creating `frontend/dist` for the first time. Vite preview alone does not include the backend proxy.

### Try these conversations

| Task | Say or type |
| --- | --- |
| Book | `Book a consultation tomorrow at 2 PM for Alex Morgan`, then `yes` |
| Reschedule | In the same call: `Reschedule my appointment tomorrow at 3 PM`, then `yes` |
| Track | `What is the status of order ORD-1042?` |
| Refund | `Request a refund for ORD-1008 because it arrived damaged`, then `yes` |
| Human | `I urgently need a human agent` |
| End | `goodbye`, End call, or DTMF `#` |

The zero-key engine also collects missing names, slots, order numbers, and refund reasons over multiple turns. It accepts tomorrow, named weekdays, AM/PM, 24-hour time, or a future `YYYY-MM-DDTHH:MM`. Appointment hours are 09:00–16:59 in the **server’s local timezone**; Docker defaults to UTC. All calls share one appointment calendar, so occupied slots are rejected. Choose a different time when repeating a demo. Refund tickets are unique per synthetic order, so repeated requests return the existing ticket.

Microphone input requires localhost or HTTPS, microphone permission, and a browser with SpeechRecognition support (usually Chrome/Edge). Browser recognition may use a vendor’s online service. TTS uses installed browser voices. **Text remains usable when either speech feature is unavailable.** Push-to-talk avoids recognizing the assistant’s speaker audio; starting the microphone sends a real interrupt event. Interim recognition results use `last: false`; final speech and text use `last: true`.

## Connect an actual Twilio phone number

The local simulator needs no Twilio account. The phone route requires a Voice-capable Twilio number, a funded/eligible account, ConversationRelay onboarding, and a public TLS endpoint that supports WebSocket upgrades. Twilio phone/STT/TTS usage is billed by Twilio; this project does not bypass those charges.

1. Copy `.env.example` to `.env` in the workspace root. Set `PUBLIC_BASE_URL` to the exact public HTTPS origin, without a trailing slash, and set `TWILIO_AUTH_TOKEN` to your account’s **Auth Token**, not an API key secret. Keep `ENGINE=demo` for a deterministic phone demonstration. `TRANSFER_NUMBER` is optional; set it to the human specialist’s E.164 number, for example `+14155550123`.
2. Expose port 8000 using your HTTPS deployment or a tunnel. For an installed ngrok CLI:

   ```powershell
   ngrok http 8000
   ```

   Put the generated HTTPS origin in `PUBLIC_BASE_URL` and restart the backend. The public host must preserve `/ws/relay` and the `X-Twilio-Signature` upgrade header. The frontend and API can use this same origin. Proxy idle timeouts should exceed call duration; use one worker with this SQLite demo.
3. In the **new Twilio Console**, go to **Communications → Voice → Settings → Privacy & Security**. Read and accept the Predictive and Generative AI/ML Features Addendum, then **Save**. In the legacy Console, use **Voice → Settings → General**. See [official ConversationRelay onboarding](https://www.twilio.com/docs/voice/conversationrelay/onboarding).
4. Open your number’s **Active Numbers** page. In the new Console, open **Voice and emergency address → Edit configuration details**, and select the region to configure. In the legacy Console, use **Phone Numbers → Manage → Active numbers → your number → Configure → Voice Configuration**.
5. Set **Accept incoming** to **Voice Calls** if shown. Set **Configure with** to **Webhooks, TwiML Bins, Functions, Studio, or Proxy**. Under **A call comes in**, select **Webhook**, set the URL to **`https://YOUR-PUBLIC-HOST/twiml/voice`**, and select **HTTP POST**. Click **Save** / **Save configuration**. See [Twilio’s current server quickstart](https://www.twilio.com/docs/voice/quickstart/server) and [number routing reference](https://help.twilio.com/articles/223135027-Configuring-Phone-Numbers-to-Receive-Voice-Calls).
6. Call the Twilio number. Twilio POSTs to `/twiml/voice`, receives the XML below, opens `/ws/relay`, sends `setup`, and receives the application’s streamed greeting. Speak one of the scenarios above. Incoming webhook and WebSocket signatures are verified using the configured public URL. The handshake accepts signatures over the equivalent HTTPS upgrade or WSS URL.

The generated TwiML has this structure; attributes are emitted by the server, not pasted into the Console:

```xml
<Response>
  <Connect action="https://YOUR-PUBLIC-HOST/twiml/relay-ended" method="POST">
    <ConversationRelay url="wss://YOUR-PUBLIC-HOST/ws/relay"
      language="en-US" dtmfDetection="true" interruptible="any"
      reportInputDuringAgentSpeech="any" partialPrompts="true"
      applicationReconnect="true" />
  </Connect>
</Response>
```

No Media Streams/audio transcoding is involved: Twilio owns phone STT/TTS; RelayOps owns text generation and tool execution. See the [official TwiML reference](https://www.twilio.com/docs/voice/conversationrelay/conversationrelay-noun).

### Human handoff

`warm_transfer` saves a structured request and summary, then the server sends a documented `{"type":"end","handoffData":"...JSON string..."}` frame. Twilio POSTs to the `<Connect action>` URL. `/twiml/relay-ended` checks **committed server-side transfer actions**, rather than trusting supplied handoff data, and returns `<Dial><Number url=".../twiml/whisper?call_id=...">` for `TRANSFER_NUMBER`. The specialist hears the caller’s reason and saved action statuses before the bridge joins them. Dial completion/failure is persisted through `/twiml/transfer-ended`.

This is a context-preserving handoff with an agent whisper, not a three-party consultation conference. Without `TRANSFER_NUMBER`, it saves the request and explains that no live destination is configured. The **browser always simulates the handoff** and shows the saved summary; it never originates a paid call. Trial-account calling restrictions and dialing permissions still apply.

### Troubleshooting a phone call

- **403/upgrade rejection:** verify the account Auth Token and the exact `PUBLIC_BASE_URL` origin. Restart after `.env` changes. The origin is used for signature validation, so it must match the tunnel/deployment seen by Twilio. An unsigned `/ws/relay` is intentionally rejected.
- **TwiML errors:** check Twilio Monitor/Debugger and that the Voice URL ends in `/twiml/voice`, with HTTP POST selected. Do not point the number at the browser simulator or the WebSocket URL.
- **No relay connection:** verify ConversationRelay onboarding, trusted HTTPS/WSS TLS, tunnel uptime, proxy upgrade support, and firewall. `GET /api/health` reports configured engine/phone handoff availability.
- **No speech in the browser:** enable voice output, try a supported browser and installed voice, or use text. The production page must be on localhost/HTTPS for microphone permission.
- **Slot already booked:** select another time. Data persists across restarts. For a fresh isolated demo, stop the app and set `DATABASE_PATH=data/another-demo.sqlite3`; no deletion is needed.

## Optional streaming LLM

Set these values in `.env`, then restart:

```dotenv
ENGINE=openai
LLM_BASE_URL=https://api.openai.com/v1
LLM_API_KEY=your-provider-key
LLM_MODEL=gpt-4o-mini
```

The adapter posts streaming **Chat Completions** requests to `${LLM_BASE_URL}/chat/completions`, preserves content token spacing, assembles fragmented tool-call argument deltas by index, validates arguments, executes real tools, and sends tool results back to the model. Choose a provider/model that supports Chat Completions streaming and function tools. `LLM_BASE_URL` can point at another compatible hosted or local service; set its key/model as required by that service. Keys stay on the backend. See [official streaming/tool-call fields](https://developers.openai.com/api/reference/resources/chat/subresources/completions/streaming-events).

The model cannot bypass the server’s confirmation gate for booking, rescheduling, or refund review. Mutation proposals return `confirmation_required`; only a subsequent explicit confirmation of the matching pending arguments commits. Topic changes invalidate an old proposal. Provider failure is recorded in the trace and falls back to the zero-key engine when no reply has streamed; if partial output or an action already exists, the assistant reports interruption and asks the caller to repeat instead of replaying an action. Tool loops are capped at four rounds. No provider calls are made in the default demo or tests.

## Protocol and architecture

```text
Twilio caller → Twilio STT/TTS ─┐
                              ├─ /ws/relay → Session/cancellation → Demo or streaming LLM
Browser STT/TTS + typed input ─┘                        │
                                             validated action tools
                                                       │
                                                   SQLite WAL
                                                       │
Browser live console ← /ws/events/{call_id} ← durable event log + summaries
```

| Incoming relay message | Behavior |
| --- | --- |
| `setup` | Bind call/session and initialize or recover persisted context; greet initial connections |
| `prompt` (`last: false`) | Record partial transcription; never run actions |
| `prompt` (`last: true`) | Process one turn; preempt active generation |
| `interrupt` | Cancel/await the generation task and HTTP stream; trim assistant history to `utteranceUntilInterrupt` |
| `dtmf` | Record digit and route `1` booking, `2` order, `3` refund, `0` human, `#` goodbye; other keys show help |
| `error` / `info` | Record relay diagnostics without emitting unsupported protocol responses |

Outgoing `/ws/relay` frames contain only documented **`text`** (including `token`, `last`, `interruptible`, `preemptible`) and **`end`** (`handoffData` is a JSON-encoded string). Empty final text tokens close a streaming talk cycle. Telemetry never goes to Twilio’s socket. Message shapes follow [Twilio’s WebSocket reference](https://www.twilio.com/docs/voice/conversationrelay/websocket-messages).

The receive loop runs independently from generation, so an interrupt is processed while text streams. Cancellation completes before a new reply starts. Already committed actions remain committed if speech is interrupted. Interrupted transcript display and summaries use the actual played prefix, even if generation completed before TTS playback did. A fresh confirmation is required after modifying a proposal.

The console’s `/ws/events/{call_id}` feed replays persisted events and follows new ones; browser reconnects deduplicate event IDs. Twilio `applicationReconnect` sessions reload SQLite context and transcript by call/session identity. Browser relay disconnection ends its session visibly; start a new call to continue. Duplicate simultaneous sockets for one call are rejected. Use a single process/worker: the active-socket registry is in memory; scaling would require a distributed lease and shared persistence.

**TTFT** is backend time from starting a response turn to sending its first nonempty text token. It includes reasoning/tools before that token, excludes browser network/TTS playback and the final utterance duration, and is not an audio end-to-end latency measurement. The chart shows measured turns after a call starts.

### Persistence and scope

`data/relayops.sqlite3` contains calls/context, append-only events, appointments, orders, refund tickets, tool audit records, and CRM summaries. Mutations and their audit rows commit in one SQLite transaction; exclusive slot constraints prevent double booking. Per-turn operation keys prevent repeated model tool calls from duplicating an action while allowing later intentional operations on the same arguments. Refund review tickets are also unique per order.

The seeded merchant is synthetic: Alex Morgan’s `ORD-1042` ($89, in transit), `ORD-1008` ($49, delivered), and `ORD-1099` ($129, processing). Bookings and reschedules are real database mutations; refund triage creates a **pending review ticket**, not a financial payment. Appointments may only be rescheduled within their owning call. This is a self-contained hackathon CRM, not an integration with a merchant’s production scheduling, payments, or CRM service.

Demo sessions use unguessable scoped tokens for relay, event-feed, and call-card access. Real phone-call records require `OPS_TOKEN` via `Authorization: Bearer ...` for operator access. Twilio HTTP signatures are checked when `TWILIO_AUTH_TOKEN` is configured; unsigned phone WebSockets are always rejected. Keep real customer data out of the public synthetic demo. Internet production use would need caller identity checks, account authorization, public-demo quotas, retention policy, and distributed capacity controls.

### Endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /api/health` | Readiness and engine/configuration flags |
| `POST /api/demo/sessions` | New isolated browser call identity + scoped access token |
| `GET /api/calls/{id}?token=...` | Summary, actions, and durable events; supports operator bearer auth |
| `WS /ws/relay?call_id=...&token=...` | Browser ConversationRelay connection |
| `WS /ws/relay` | Genuine Twilio connection with signed upgrade |
| `WS /ws/events/{id}?token=...` | Separate live console telemetry, with durable replay |
| `GET/POST /twiml/voice` | Incoming call TwiML |
| `POST /twiml/relay-ended` | Connect action callback and human routing |
| `POST /twiml/whisper?call_id=...` | Specialist’s pre-bridge summary |
| `POST /twiml/transfer-ended` | Persist Dial outcome and close the call |

## Verify

From the workspace root, ordinary PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

```powershell
npm --prefix frontend run build
```

```powershell
npm --prefix frontend audit
```

Tests use temporary databases and mocked provider SSE; no paid services or credentials are needed. Coverage includes TwiML, webhook/upgrade signatures, token isolation, the full relay protocol, partial prompts, barge-in and playback history reconciliation, task/HTTP-stream cancellation, persistence, transactions, idempotency, slot conflicts, confirmation/cancellation, multi-turn workflows, handoff/whisper/failure callbacks, and fragmented LLM tool streams. See [DEMO_SCRIPT.md](DEMO_SCRIPT.md) for a browser/phone walkthrough and verification limits.

## Docker

The multi-stage Dockerfile builds the frontend and serves the complete app from one non-root Python container. With Docker installed, run from the workspace root:

```powershell
docker build -t relayops .
```

```powershell
docker run --rm -p 8000:8000 -v relayops-data:/app/data relayops
```

For real phone calls or the LLM, add `--env-file .env` before `relayops`. Leave `DATABASE_PATH` unset or use `/app/data/relayops.sqlite3` in that file. The named volume preserves SQLite state. The image includes a healthcheck at `/api/health`.

## Project map

```text
backend/
  main.py            HTTP/TwiML, signatures, scoped sessions, telemetry
  relay.py           ConversationRelay protocol and cancellable turns
  engines.py         Zero-key dialogue + compatible streaming LLM
  tools.py           Validated tool schemas and transactional actions
  store.py           SQLite schema, events, summaries
  tests/             Protocol, action, conversation, HTTP, SSE tests
frontend/
  src/App.tsx        Interactive simulator and operations console
  src/speech.ts      Browser STT types + incremental TTS/played-prefix tracking
  src/styles.css     Responsive Tailwind-backed interface
  package-lock.json  Reproducible frontend dependencies
```

MIT licensed. See [LICENSE](LICENSE).
