# Competition: Twilio Voice AI Hackathon ($30,000 Prize Pool, Deadline: Jan 25, 2027)
URL: https://twilio.devpost.com/
Track 1: The Voice AI Agent ($7,500 1st / $3,000 2nd) — Real-time interactive voice AI agent built with Twilio ConversationRelay (recommended) or Media Streams.

## Product Blueprint: RelayOps — Zero-Hold Real-Time Voice AI Concierge & Action Hotline (Twilio ConversationRelay)
1. **Twilio ConversationRelay Server (`backend/` — Python FastAPI + WebSocket)**:
   - Implements genuine Twilio TwiML `/twiml/voice` webhook returning `<Connect><ConversationRelay url="wss://.../ws/relay" .../></Connect>` XML;
   - Full ConversationRelay WebSocket protocol handler (`setup`, `prompt`, `interrupt` barge-in handling, `dtmf`, `error`, outbound `text` token streaming + `end`);
   - Real tool-calling action engine (appointment booking/rescheduling, order status & refund triage, urgent human warm-transfer with live structured call summary) persisted in SQLite;
   - Pluggable OpenAI-compatible streaming LLM + rock-solid Zero-Key Demo Conversation Engine so judges can test full voice/text/interrupt flows live without needing paid Twilio credits!
2. **Interactive Call Simulator & Live Ops Console (`frontend/` — React + TS + Vite + Tailwind)**:
   - Browser Web Speech API (STT/TTS) Voice Call Simulator speaking directly over the exact same `/ws/relay` ConversationRelay WebSocket protocol (including live Barge-In Interrupt button & DTMF keypad!) so judges can test voice calls directly in browser even without dialing a US number;
   - Live call transcript, tool-execution trace, latency tracker (TTFT ms), and post-call structured CRM action card.
3. **Tests & Docs**: `pytest` (including WebSocket ConversationRelay protocol & barge-in tests!) + `npm run build` PASSING + `README.md` (with exact Twilio Console webhook setup) + `DEMO_SCRIPT.md` + MIT `LICENSE`.
