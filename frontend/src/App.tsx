import { type CSSProperties, useCallback, useEffect, useRef, useState } from 'react'
import { Activity, ArrowDownToLine, ArrowRight, ArrowUpRight, AudioLines, BookOpen, CalendarDays, Check, CheckCheck,
  ChevronDown, ChevronRight, CircleHelp, ClipboardList, Clock3, Code2, Copy, CornerDownLeft, Cpu, Database, Delete,
  ExternalLink, Filter, Gauge, Grid3x3, Headphones, LayoutDashboard, LoaderCircle, Mic, MicOff, MoreHorizontal, Package,
  Phone, PhoneOff, Radio, ShieldAlert, ShieldCheck, Sparkles, Square, Terminal, Timer, Volume2, VolumeX, Wrench, X, Zap } from 'lucide-react'
import { Recognition, VoiceOutput } from './speech'

type Data = Record<string, unknown>
type OpsEvent = { id: number; kind: string; data: Data; created_at: string }
type Session = { call_id: string; session_id: string; token: string }
type Turn = { role: string; text: string; turn_id?: string; interrupted?: boolean }
type Action = { tool: string; ok?: boolean; confirmation_required?: boolean; error?: string; status?: string; [key: string]: unknown }
type Summary = { customer: string; intent: string; next_step: string; status: string; actions: Action[]; request: string; call_id: string; interruptions: number }
type Health = { engine: string; twilio_configured: boolean; transfer_configured: boolean }
const wsURL = (path: string) => `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}${path}`
const labels: Record<string, string> = { book_appointment: 'Book appointment', reschedule_appointment: 'Reschedule appointment', order_status: 'Look up order', triage_refund: 'Refund review', warm_transfer: 'Human handoff' }
const scenarios = [
  { title: 'Book an appointment', detail: 'Find a time. Make it official.', icon: CalendarDays, color: 'violet', prompt: 'Book a consultation tomorrow at 2 PM for Alex Morgan' },
  { title: 'Where’s my order?', detail: 'Real answers, in real time.', icon: Package, color: 'cyan', prompt: 'What is the status of order ORD-1042?' },
  { title: 'Request a refund', detail: 'Triage with a human touch.', icon: ArrowDownToLine, color: 'amber', prompt: 'Request a refund for ORD-1008 because it arrived damaged' },
  { title: 'Talk to a specialist', detail: 'All the context comes along.', icon: Headphones, color: 'emerald', prompt: 'I urgently need to speak with a human agent' },
]
const dtmfHints: Record<string, string> = { '1': 'BOOK', '2': 'ORDER', '3': 'REFUND', '0': 'HUMAN', '#': 'END' }
const dtmfFreqs: Record<string, [number, number]> = {
  '1': [697, 1209], '2': [697, 1336], '3': [697, 1477],
  '4': [770, 1209], '5': [770, 1336], '6': [770, 1477],
  '7': [852, 1209], '8': [852, 1336], '9': [852, 1477],
  '*': [941, 1209], '0': [941, 1336], '#': [941, 1477],
}
const fmtTime = (seconds: number) => `${Math.floor(seconds / 60).toString().padStart(2, '0')}:${(seconds % 60).toString().padStart(2, '0')}`
const tier = (ms?: number | null) => ms === undefined || ms === null ? 'none' : ms < 450 ? 'fast' : ms < 1000 ? 'ok' : 'slow'
const actionRef = (a: Action) => {
  const ref = a.appointment_id || a.ticket_id || a.order_id || a.id
  return typeof ref === 'string' && ref ? ref : ''
}
// Deterministic acoustic radial bars for the voice stage orb.
const RADIAL = Array.from({ length: 72 }, (_, i) => 0.35 + Math.abs(Math.sin(i * 1.37) * Math.cos(i * 0.61)) * 0.65)

function playDtmfTone(digit: string) {
  const pair = dtmfFreqs[digit]
  if (!pair || typeof window === 'undefined') return
  try {
    const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
    if (!AudioCtx) return
    const ctx = new AudioCtx()
    const now = ctx.currentTime
    const gain = ctx.createGain()
    gain.gain.setValueAtTime(0.001, now)
    gain.gain.exponentialRampToValueAtTime(0.07, now + 0.01)
    gain.gain.exponentialRampToValueAtTime(0.001, now + 0.11)
    gain.connect(ctx.destination)
    for (const freq of pair) {
      const osc = ctx.createOscillator()
      osc.type = 'sine'
      osc.frequency.value = freq
      osc.connect(gain)
      osc.start(now)
      osc.stop(now + 0.12)
    }
    setTimeout(() => { void ctx.close() }, 180)
  } catch { /* AudioContext blocked or unavailable */ }
}

export default function App() {
  const [health, setHealth] = useState<Health | null>(null)
  const [status, setStatus] = useState<'idle' | 'connecting' | 'live' | 'ending' | 'ended'>('idle')
  const [session, setSession] = useState<Session | null>(null)
  const activeSession = useRef<Session | null>(null)
  const [turns, setTurns] = useState<Turn[]>([])
  const [liveText, setLiveText] = useState('')
  const [events, setEvents] = useState<OpsEvent[]>([])
  const [latencies, setLatencies] = useState<number[]>([])
  const [summary, setSummary] = useState<Summary | null>(null)
  const [input, setInput] = useState('')
  const [muted, setMuted] = useState(false)
  const [listening, setListening] = useState(false)
  const [speaking, setSpeaking] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [seconds, setSeconds] = useState(0)
  const [error, setError] = useState('')
  const [tab, setTab] = useState<'transcript' | 'protocol'>('transcript')
  const [hideTokens, setHideTokens] = useState(true)
  const [keypad, setKeypad] = useState(false)
  const [dtmfSent, setDtmfSent] = useState('')
  const [copied, setCopied] = useState(false)
  const [help, setHelp] = useState(false)
  const [traceOpen, setTraceOpen] = useState(true)
  const relay = useRef<WebSocket | null>(null)
  const feed = useRef<WebSocket | null>(null)
  const voice = useRef<VoiceOutput | null>(null)
  if (!voice.current) voice.current = new VoiceOutput()
  const recognition = useRef<Recognition | null>(null)
  const textRef = useRef('')
  const streamOpen = useRef(false)
  const interrupted = useRef(false)
  const seenEvents = useRef(new Set<number>())
  const transcriptEnd = useRef<HTMLDivElement | null>(null)
  const pendingScenario = useRef<string | null>(null)
  const started = useRef(0)
  const reconnectTimer = useRef<ReturnType<typeof setTimeout>>()
  const stateRef = useRef(status)
  stateRef.current = status

  useEffect(() => {
    fetch('/api/health').then(r => { if (!r.ok) throw new Error(); return r.json() }).then(setHealth).catch(() => setError('Backend is offline. Start the FastAPI server on port 8000.'))
    voice.current!.onSpeaking = setSpeaking
    return () => { relay.current?.close(); feed.current?.close(); recognition.current?.abort(); voice.current?.stop(); clearTimeout(reconnectTimer.current) }
  }, [])
  useEffect(() => { voice.current!.enabled = !muted; if (muted) voice.current!.stop() }, [muted])
  useEffect(() => {
    if (status !== 'live' && status !== 'ending') return
    const interval = setInterval(() => setSeconds(Math.floor((Date.now() - started.current) / 1000)), 1000)
    return () => clearInterval(interval)
  }, [status])
  useEffect(() => { const body = transcriptEnd.current?.parentElement; body?.scrollTo({ top: body.scrollHeight, behavior: 'smooth' }) }, [turns, liveText])

  const refreshSummary = useCallback(async (current: Session) => {
    try {
      const response = await fetch(`/api/calls/${current.call_id}?token=${encodeURIComponent(current.token)}`)
      if (!response.ok) throw new Error('Could not fetch call card')
      const result = await response.json()
      if (activeSession.current?.call_id === current.call_id) setSummary(result.summary)
    } catch { if (activeSession.current?.call_id === current.call_id) setError('Call card could not be refreshed. Your actions remain saved on the server.') }
  }, [])

  const interruptCall = useCallback(() => {
    if (relay.current?.readyState !== WebSocket.OPEN) return
    const heard = voice.current!.heard
    relay.current.send(JSON.stringify({ type: 'interrupt', utteranceUntilInterrupt: heard, durationUntilInterruptMs: voice.current!.elapsed }))
    interrupted.current = true; streamOpen.current = false
    voice.current!.stop(); setGenerating(false); setLiveText('')
  }, [])

  const sendPrompt = useCallback((text: string) => {
    if (!text.trim() || relay.current?.readyState !== WebSocket.OPEN) return
    if (streamOpen.current || window.speechSynthesis?.speaking || window.speechSynthesis?.pending) interruptCall()
    interrupted.current = false
    relay.current.send(JSON.stringify({ type: 'prompt', voicePrompt: text.trim(), lang: 'en-US', last: true }))
    setInput(''); setError(''); setGenerating(true)
  }, [interruptCall])

  const startCall = async (scenario?: string) => {
    if (status === 'connecting' || status === 'ending') return
    if (status === 'live') { if (scenario) sendPrompt(scenario); return }
    relay.current?.close(); feed.current?.close(); clearTimeout(reconnectTimer.current)
    activeSession.current = null
    setStatus('connecting'); setError(''); setTurns([]); setEvents([]); setLatencies([]); setSummary(null)
    setLiveText(''); setSeconds(0); setKeypad(false); setDtmfSent(''); setCopied(false); seenEvents.current.clear()
    pendingScenario.current = scenario || null
    try {
      const response = await fetch('/api/demo/sessions', { method: 'POST' })
      if (!response.ok) throw new Error('Could not create demo session')
      const current: Session = await response.json()
      activeSession.current = current
      setSession(current)
      const suffix = `?token=${encodeURIComponent(current.token)}`
      const connectFeed = () => {
        const socket = new WebSocket(wsURL(`/ws/events/${current.call_id}${suffix}`))
        feed.current = socket
        socket.onmessage = message => {
          if (feed.current !== socket || activeSession.current?.call_id !== current.call_id) return
          const event: OpsEvent = JSON.parse(message.data)
          if (seenEvents.current.has(event.id)) return
          seenEvents.current.add(event.id)
          setEvents(old => [...old, event])
          const d = event.data
          if (event.kind === 'transcript') {
            setTurns(old => [...old, { role: String(d.role), text: String(d.text), turn_id: d.turn_id ? String(d.turn_id) : undefined }])
          } else if (event.kind === 'interrupt') {
            setTurns(old => old.map(t => t.turn_id === d.turn_id ? { ...t, text: String(d.heard || ''), interrupted: true } : t))
          } else if (event.kind === 'latency') setLatencies(old => [...old, Number(d.ttft_ms)])
          else if (event.kind === 'engine_fallback') setError('LLM provider unavailable. Zero-key engine is taking over this turn.')
          if (['tool', 'ended', 'disconnected', 'turn_finished', 'interrupt'].includes(event.kind)) void refreshSummary(current)
        }
        socket.onclose = () => {
          if (feed.current === socket && ['live', 'ending'].includes(stateRef.current)) reconnectTimer.current = setTimeout(connectFeed, 1200)
        }
      }
      connectFeed()
      const socket = new WebSocket(wsURL(`/ws/relay?call_id=${current.call_id}&token=${encodeURIComponent(current.token)}`))
      relay.current = socket
      socket.onopen = () => {
        socket.send(JSON.stringify({ type: 'setup', sessionId: current.session_id, callSid: current.call_id, from: 'Browser guest', to: 'RelayOps', callType: 'browser', customParameters: {} }))
        started.current = Date.now(); setStatus('live')
      }
      socket.onmessage = message => {
        if (relay.current !== socket || activeSession.current?.call_id !== current.call_id) return
        const data = JSON.parse(message.data)
        if (data.type === 'text') {
          if (interrupted.current) return
          if (!streamOpen.current) { textRef.current = ''; voice.current!.begin(); streamOpen.current = true }
          textRef.current += data.token
          setLiveText(textRef.current)
          voice.current!.push(data.token, data.last)
          setGenerating(!data.last)
          if (data.last) {
            streamOpen.current = false
            setLiveText('')
            if (pendingScenario.current) {
              const prompt = pendingScenario.current; pendingScenario.current = null
              setTimeout(() => sendPrompt(prompt), 120)
            }
          }
        } else if (data.type === 'end') {
          const handoff = JSON.parse(data.handoffData)
          setSummary(handoff.summary); setStatus('ended'); setGenerating(false)
          recognition.current?.abort(); setListening(false)
          // Let final speech finish; only explicit interruption cancels playback.
          socket.close(1000)
          void refreshSummary(current)
        }
      }
      socket.onerror = () => setError('Relay connection failed. Check that the backend and WebSocket proxy are running.')
      socket.onclose = () => {
        if (relay.current !== socket) return
        if (stateRef.current === 'connecting') setError('Could not connect to the relay. Try starting a new call.')
        setStatus('ended'); setGenerating(false); setLiveText(''); recognition.current?.abort(); setListening(false)
        setTimeout(() => void refreshSummary(current), 150)
      }
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not start call'); setStatus('idle') }
  }

  const hangUp = () => {
    if (status !== 'live') return
    recognition.current?.abort(); setListening(false)
    sendPrompt('goodbye'); setStatus('ending')
  }
  const toggleMic = () => {
    if (listening) { recognition.current?.abort(); setListening(false); return }
    const Constructor = window.SpeechRecognition || window.webkitSpeechRecognition
    if (!Constructor) { setError('Speech recognition is unavailable in this browser. Use the text box below, or try Chrome / Edge.'); return }
    interruptCall()
    const instance = new Constructor()
    instance.lang = 'en-US'; instance.continuous = false; instance.interimResults = true
    instance.onresult = event => {
      const results = Array.from(event.results)
      const text = results.map(result => result[0].transcript).join(' ')
      setInput(text)
      if (results.some(result => result.isFinal)) { sendPrompt(text); instance.abort() }
      else if (relay.current?.readyState === WebSocket.OPEN) relay.current.send(JSON.stringify({ type: 'prompt', voicePrompt: text, lang: 'en-US', last: false }))
    }
    instance.onerror = event => { setError(`Microphone: ${event.error}. You can always type instead.`); setListening(false) }
    instance.onend = () => setListening(false)
    recognition.current = instance
    try { instance.start(); setListening(true) } catch { setError('Microphone could not start. Check permission and try again.'); setListening(false) }
  }
  const sendDigit = (digit: string) => {
    if (relay.current?.readyState !== WebSocket.OPEN) return
    if (!muted) playDtmfTone(digit)
    interruptCall(); interrupted.current = false
    relay.current.send(JSON.stringify({ type: 'dtmf', digit }))
    setGenerating(true)
    setDtmfSent(old => (old + digit).slice(-12))
  }
  const download = () => {
    if (!summary) return
    const url = URL.createObjectURL(new Blob([JSON.stringify(summary, null, 2)], { type: 'application/json' }))
    const anchor = document.createElement('a'); anchor.href = url; anchor.download = `relayops-${summary.call_id}.json`; anchor.click()
    URL.revokeObjectURL(url)
  }
  const copySummary = async () => {
    if (!summary) return
    try {
      await navigator.clipboard.writeText(JSON.stringify(summary, null, 2))
      setCopied(true)
      setTimeout(() => setCopied(false), 1800)
    } catch { /* clipboard unavailable */ }
  }

  const live = status === 'live'
  const busy = status === 'connecting' || status === 'ending'
  const toolEvents = events.filter(e => e.kind === 'tool')
  const visibleEvents = hideTokens ? events.filter(e => e.kind !== 'token') : events
  const completed = summary?.actions.filter(a => a.ok).length || 0
  const lastDecision = [...events].reverse().find(e => e.kind === 'tool' || e.kind === 'proposal_superseded' || e.kind === 'ended')
  const pendingEvent = live && lastDecision?.kind === 'tool' && (lastDecision.data.result as Action | undefined)?.confirmation_required ? lastDecision : null
  const pendingCount = pendingEvent ? 1 : (summary?.actions.filter(a => !a.ok && a.confirmation_required).length || 0)
  const lastLatency = latencies.at(-1)
  const meanLatency = latencies.length ? Math.round(latencies.reduce((a, b) => a + b, 0) / latencies.length) : null
  const bestLatency = latencies.length ? Math.round(Math.min(...latencies)) : null
  const interruptCount = events.filter(e => e.kind === 'interrupt').length
  const voiceState = listening ? 'listening' : speaking ? 'speaking' : generating ? 'thinking' : live ? 'live' : busy ? 'connecting' : status === 'ended' ? 'ended' : 'idle'
  const voiceLabel = ({ listening: 'Listening', speaking: 'Speaking', thinking: 'Thinking', live: 'On the line', connecting: status === 'ending' ? 'Ending call' : 'Connecting', ended: 'Call complete', idle: 'Ready' } as Record<string, string>)[voiceState]
  const animated = ['listening', 'speaking', 'thinking'].includes(voiceState)
  const headline = status === 'idle' ? 'Meet your next best agent.' : status === 'connecting' ? 'Dialing RelayOps…' : status === 'ended' ? 'Call wrapped up.' : 'You’re on with RelayOps.'
  const nav = (id: string) => document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })

  return <div className="app-shell">
    <div className="ambient" aria-hidden="true"><span className="glow g1" /><span className="glow g2" /><span className="glow g3" /><span className="grid-tex" /></div>
    <aside className="sidebar">
      <a className="brand" href="/" aria-label="RelayOps home"><span className="brand-icon"><AudioLines size={19} strokeWidth={2.2} /></span><span className="brand-word">relay<em>ops</em></span></a>
      <div className="workspace-switch"><span className="workspace-avatar">R</span><div><b>RelayOps Workspace</b><small>Demo environment</small></div><ChevronDown size={14} /></div>
      <div className="nav-label">Workspace</div>
      <button className="nav-item selected" onClick={() => nav('console')}><LayoutDashboard size={16} /><span className="nav-text">Live console</span><span className={`nav-live ${live ? 'on' : ''}`} /></button>
      <button className="nav-item" onClick={() => { setTab('transcript'); nav('transcript') }}><ClipboardList size={16} /><span className="nav-text">Call transcript</span>{turns.length > 0 && <span className="nav-count">{turns.length}</span>}</button>
      <button className="nav-item" onClick={() => { setTraceOpen(true); nav('trace') }}><Zap size={16} /><span className="nav-text">Action engine</span><span className="nav-count">{completed}</span></button>
      <div className="nav-label second">Developer</div>
      <button className="nav-item" onClick={() => { setTab('protocol'); nav('transcript') }}><Code2 size={16} /><span className="nav-text">Protocol inspector</span>{visibleEvents.length > 0 && <span className="nav-count mono">{visibleEvents.length}</span>}</button>
      <button className="nav-item" onClick={() => setHelp(true)}><BookOpen size={16} /><span className="nav-text">Quickstart guide</span><ExternalLink size={12} className="nav-external" /></button>
      <div className="sidebar-bottom">
        <div className="demo-note"><div className="demo-note-head"><Sparkles size={15} /><b>Big actions. Zero keys.</b></div><p>The full experience, without API keys or phone credits.</p><span className="engine-chip"><span className="dot pulse" />{health?.engine === 'openai' ? 'LLM engine enabled' : 'Zero-key engine enabled'}</span></div>
        <button className="profile" onClick={() => setHelp(true)}><span className="profile-avatar">JD</span><div><b>Judge’s workspace</b><small>Twilio Voice AI Hackathon</small></div><MoreHorizontal size={16} /></button>
      </div>
    </aside>

    <div className="main-shell">
      <header className="topbar">
        <div className="crumbs"><span>Workspace</span><ChevronRight size={13} /><b>Live console</b>{session && <span className="session-chip mono" title="Active call id">{session.call_id.slice(-10)}</span>}</div>
        <div className="topbar-right">
          <span className={`system-status ${health ? '' : 'offline'}`}><span className="dot pulse" />{health ? 'All systems operational' : 'Connecting to backend'}</span>
          <span className="top-divider" />
          <span className="powered"><TwilioMark />Built with <b>Twilio</b> ConversationRelay</span>
          <span className="top-divider" />
          <button className="icon-button" aria-label="Help" onClick={() => setHelp(true)}><CircleHelp size={18} /></button>
          <span className="top-avatar">JD</span>
        </div>
      </header>
      <main id="console">
        <div className="page-heading">
          <div><div className="eyebrow"><span className="dot pulse" />Real-time voice operations</div><h1>Good conversations. <span className="grad">Great outcomes.</span></h1></div>
          <p>Your voice concierge, with the power to get things done — streamed token by token over <code>/ws/relay</code>, every action committed to SQLite.</p>
        </div>

        <div className="metrics-grid">
          <div className="metric-card">
            <div className="metric-label"><span><Cpu size={13} />Conversation engine</span><span className={`state-pill ${health ? 'ok' : 'warn'}`}>{health ? 'Ready' : 'Offline'}</span></div>
            <div className="metric-value">{health?.engine === 'openai' ? 'Streaming LLM' : 'Zero-key demo'}</div>
            <div className="metric-detail"><span>{health?.twilio_configured ? 'Twilio phone line configured' : 'Browser simulator · no keys needed'}</span><span className="tags"><i>STT</i><i>LLM</i><i>TTS</i></span></div>
          </div>
          <div className={`metric-card ttft tier-${tier(lastLatency)}`}>
            <div className="metric-label"><span><Gauge size={13} />First-token latency</span><span className="metric-hint mono">TTFT</span></div>
            <div className="metric-value">{lastLatency !== undefined ? <><b className="mono">{Math.round(lastLatency)}</b><small>ms</small></> : <b className="dim">—</b>}</div>
            <div className="metric-detail"><span>{meanLatency !== null ? <>avg <b className="mono">{meanLatency}</b> · best <b className="mono">{bestLatency}</b> ms</> : 'Measured live, every turn'}</span></div>
            <LatencyChart values={latencies} />
          </div>
          <div className="metric-card">
            <div className="metric-label"><span><CheckCheck size={13} />Actions completed</span>{pendingCount > 0 && <span className="state-pill warn">{pendingCount} awaiting yes</span>}</div>
            <div className="metric-value"><b className="mono">{String(completed).padStart(2, '0')}</b><small>committed</small></div>
            <div className="metric-detail"><span><Database size={11} />SQLite ledger</span><span className="tags"><i>Book</i><i>Track</i><i>Resolve</i></span></div>
          </div>
          <div className={`metric-card connection ${live ? 'is-live' : ''}`}>
            <div className="metric-label"><span><Radio size={13} />Connection</span><span className="signal" aria-hidden="true"><i /><i /><i /><i /></span></div>
            <div className="metric-value"><span className={`metric-status ${live ? 'connected' : busy ? 'busy' : ''}`} />{live ? 'Connected' : busy ? (status === 'ending' ? 'Ending…' : 'Connecting…') : status === 'ended' ? 'Call ended' : 'Standing by'}</div>
            <div className="metric-detail"><span className="mono">{session ? `session …${session.call_id.slice(-8)}` : 'ConversationRelay WebSocket'}</span>{(live || status === 'ending') && <span className="mono timer-mini">{fmtTime(seconds)}</span>}</div>
          </div>
        </div>

        {error && <div role="alert" className="error-banner"><CircleHelp size={16} /><span>{error}</span><button onClick={() => setError('')} aria-label="Dismiss error"><X size={15} /></button></div>}

        <div className="console-grid">
          <section className={`panel call-panel state-${voiceState}`}>
            <div className="panel-heading"><div><span className="panel-heading-icon violet"><Phone size={15} /></span><h2>Voice simulator</h2></div><span className={`mini-badge ${live ? 'live-pill' : ''}`}><span className={`dot ${live ? 'pulse' : 'gray'}`} />{live ? 'LIVE CALL' : 'BROWSER CALL'}</span></div>
            <div className="call-stage">
              <div className={`orb-wrap ${animated ? 'animating' : ''}`}>
                <div className="radial" aria-hidden="true">{RADIAL.map((h, i) => <i key={i} style={{ '--r': `${i * 5}deg`, '--h': h, '--d': `${(i % 12) * 0.07}s` } as CSSProperties} />)}</div>
                <div className="orb-halo" aria-hidden="true" />
                <div className="orb-ring r1" aria-hidden="true" /><div className="orb-ring r2" aria-hidden="true" />
                <div className="agent-orb"><span className="orb-core" /><span className="orb-sheen" />{listening ? <Mic size={34} strokeWidth={1.8} /> : <AudioLines size={36} strokeWidth={1.8} />}</div>
              </div>
              <span className="voice-state"><span className="dot" />{voiceLabel}{(live || status === 'ending') && <><span className="vs-div" /><span className="mono">{fmtTime(seconds)}</span></>}</span>
              <h3>{headline}</h3>
              <p className="stage-copy">{listening ? 'Listening… speak your request.' : speaking ? 'RelayOps is speaking. You can interrupt anytime.' : generating ? 'Thinking and taking action…' : live ? 'You’re connected. Say hello or type below.' : status === 'ended' ? 'All wrapped up. Your call summary is ready.' : 'Natural conversation. Real action. No hold music.'}</p>
              <div className={`waveform ${speaking || listening || generating ? 'animating' : ''}`} aria-hidden="true">{Array.from({ length: 48 }, (_, i) => <i key={i} style={{ height: `${6 + Math.sin(i * 1.7) ** 2 * (i > 9 && i < 38 ? 26 : 10)}px`, animationDelay: `${i * 0.037}s` }} />)}</div>
              <div className="call-controls">
                <button className={`round-control ${listening ? 'listening' : ''}`} disabled={!live} onClick={toggleMic} aria-label={listening ? 'Stop microphone' : 'Start microphone'} title="Push to talk">{listening ? <MicOff size={18} /> : <Mic size={18} />}</button>
                <button className={`call-button ${live ? 'hangup' : ''}`} disabled={busy} onClick={() => live ? hangUp() : void startCall()}>{busy ? <LoaderCircle className="spin" size={18} /> : live ? <PhoneOff size={18} /> : <Phone size={18} />}{live ? 'End call' : status === 'ended' ? 'Start a new call' : status === 'ending' ? 'Ending call…' : status === 'connecting' ? 'Connecting…' : 'Start demo call'}</button>
                <button className={`round-control ${muted ? 'muted' : ''}`} onClick={() => setMuted(!muted)} aria-label={muted ? 'Enable voice output' : 'Mute voice output'} title={muted ? 'Voice output off' : 'Voice output on'}>{muted ? <VolumeX size={18} /> : <Volume2 size={18} />}</button>
              </div>
              <span className="mic-hint">{live ? 'Tap the mic to speak · or type your message' : 'No phone number or API key needed'}</span>
            </div>
            <div className="secondary-controls">
              <button className="interrupt-button" disabled={!live} onClick={interruptCall} title="Stop speech and generation"><span className="ib-icon"><Square size={10} fill="currentColor" /></span>Barge-in<kbd>Esc</kbd></button>
              <button className={`keypad-toggle ${keypad ? 'open' : ''}`} disabled={!live} onClick={() => setKeypad(!keypad)} aria-expanded={keypad}><Grid3x3 size={14} />DTMF keypad<ChevronDown size={13} className="chev" /></button>
            </div>
            {keypad && <div className="keypad-wrap">
              <div className="dial-display"><span className="mono">{dtmfSent || <em>Tap a key — tones go over /ws/relay</em>}</span>{dtmfSent && <button onClick={() => setDtmfSent('')} aria-label="Clear dial display"><Delete size={14} /></button>}</div>
              <div className="keypad" aria-label="DTMF keypad">{'123456789*0#'.split('').map(digit => <button key={digit} className={dtmfHints[digit] ? 'mapped' : ''} onClick={() => sendDigit(digit)} aria-label={`DTMF ${digit}`}>{digit}<small>{dtmfHints[digit] || '·'}</small></button>)}</div>
            </div>}
            <div className="call-stats">
              <div><span><Timer size={11} />TTFT</span><b className={`mono tier-${tier(lastLatency)}`}>{lastLatency !== undefined ? `${Math.round(lastLatency)}ms` : '—'}</b></div>
              <div><span><Activity size={11} />Turns</span><b className="mono">{turns.length}</b></div>
              <div><span><Square size={9} />Barge-ins</span><b className="mono">{interruptCount}</b></div>
              <div><span><Wrench size={11} />Tools</span><b className="mono">{toolEvents.length}</b></div>
            </div>
            <div className="connection-note"><ShieldCheck size={12} /><span>Same protocol. Browser or phone.</span><span className="small-dot" /><code>/ws/relay</code></div>
          </section>

          <section id="transcript" className="panel transcript-panel">
            <div className="transcript-heading">
              <div className="tabs" role="tablist">
                <button role="tab" aria-selected={tab === 'transcript'} className={tab === 'transcript' ? 'active' : ''} onClick={() => setTab('transcript')}><ClipboardList size={14} />Live transcript{turns.length > 0 && <span className="tab-count">{turns.length}</span>}</button>
                <button role="tab" aria-selected={tab === 'protocol'} className={tab === 'protocol' ? 'active' : ''} onClick={() => setTab('protocol')}><Code2 size={14} />Protocol{visibleEvents.length > 0 && <span className="tab-count">{visibleEvents.length}</span>}</button>
              </div>
              <span className={`live-label ${live ? 'on' : ''}`}><span className={`dot ${live ? 'pulse' : 'gray'}`} />{live ? 'STREAMING' : status === 'ended' ? 'ARCHIVED' : 'PREVIEW'}</span>
            </div>
            <div className={`transcript-body ${tab === 'protocol' ? 'is-protocol' : ''}`} aria-live="polite">
              {tab === 'protocol' ? <div className="protocol-log">
                <div className="protocol-caption">
                  <span><Terminal size={12} />Wire frames · <code>/ws/events/{session ? session.call_id.slice(-8) : '…'}</code></span>
                  {events.length > 0 && <button className={`proto-filter ${hideTokens ? 'on' : ''}`} onClick={() => setHideTokens(!hideTokens)}><Filter size={11} />{hideTokens ? `Hide tokens (${events.length - visibleEvents.length})` : 'Showing all frames'}</button>}
                </div>
                {visibleEvents.length ? visibleEvents.map(event => <div className={`proto-row k-${event.kind}`} key={event.id}><div className="proto-head"><span className="mono">{new Date(event.created_at).toLocaleTimeString()}</span><b>{event.kind}</b><span className="proto-id mono">#{event.id}</span></div><pre>{JSON.stringify(event.data, null, 2)}</pre></div>) : <p className="proto-empty">Start a call to inspect the ConversationRelay wire protocol and tool events.</p>}
              </div> : <>
                <div className="transcript-date"><span />{turns.length ? 'Today’s conversation' : 'Your next conversation starts here'}<span /></div>
                {!turns.length && !liveText && <div className="message"><span className="message-avatar"><AudioLines size={15} /></span><div><div className="message-name">RelayOps<span className="ai-tag">AI CONCIERGE</span></div><div className="message-bubble">Hi there! I’m RelayOps. From booking a time to sorting out an order, I’m here to help.<br /><br />Start a demo call, or pick a scenario below to see me in action.</div><small className="delivered">Ready to listen, ready to act.</small></div></div>}
                {turns.map((turn, i) => <Message key={`${i}-${turn.turn_id}`} turn={turn} />)}
                {liveText && <Message turn={{ role: 'assistant', text: liveText }} streaming />}
                {generating && !liveText && <div className="thinking"><span /><span /><span /><small>RelayOps is responding</small></div>}
                {!turns.length && !liveText && <div className="empty-transcript-note"><span><Zap size={14} /></span><p>More than a conversation.<br /><b>Watch actions happen as you speak.</b></p></div>}
              </>}
              <div ref={transcriptEnd} />
            </div>
            {pendingEvent && <div className="confirm-bar"><div className="confirm-copy"><ShieldAlert size={15} /><span><b>Confirmation required:</b> {labels[String(pendingEvent.data.tool)] || String(pendingEvent.data.tool)}</span></div><div className="confirm-actions"><button className="confirm-yes" onClick={() => sendPrompt('yes')}><Check size={13} strokeWidth={3} />Confirm “yes”</button><button className="confirm-no" onClick={() => sendPrompt('no')}>Cancel</button></div></div>}
            <form className="message-input" onSubmit={event => { event.preventDefault(); sendPrompt(input) }}><span className="input-spark">{listening ? <Mic size={16} /> : <Sparkles size={16} />}</span><input aria-label="Message RelayOps" value={input} onChange={event => setInput(event.target.value)} disabled={!live} placeholder={live ? 'Type a message to RelayOps…' : 'Start a call to send a message…'} /><button aria-label="Send message" disabled={!live || !input.trim()}><ArrowRight size={17} /></button></form>
            <div className="input-caption"><span>Voice not your thing? Text works too.</span><span><kbd><CornerDownLeft size={10} /></kbd>to send<kbd>Esc</kbd>to interrupt</span></div>
          </section>

          <div className="side-stack">
            <section id="trace" className="panel trace-panel">
              <button className="panel-heading trace-toggle" onClick={() => setTraceOpen(!traceOpen)} aria-expanded={traceOpen}><div><span className="panel-heading-icon amber"><Zap size={15} /></span><h2>Action trace</h2><span className="trace-count mono">{toolEvents.length}</span></div><ChevronDown size={16} className={traceOpen ? '' : 'collapsed'} /></button>
              {traceOpen && <div className="trace-body">{toolEvents.length ? <div className="timeline">{toolEvents.map(event => { const result = event.data.result as Action; const ref = actionRef(result); const state = result.ok ? 'success' : result.confirmation_required ? 'pending' : 'failed'; return <div className={`trace-row ${state}`} key={event.id}><span className={`trace-status ${state}`}>{result.ok ? <Check size={12} strokeWidth={3} /> : result.confirmation_required ? <Clock3 size={12} /> : <X size={12} strokeWidth={3} />}</span><div><div className="trace-title"><b>{labels[String(event.data.tool)] || String(event.data.tool)}</b><span className="trace-time mono">{new Date(event.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</span></div><div className="trace-sub"><code className="trace-fn">{String(event.data.tool)}()</code>{ref && <span className="ref-pill mono">{ref}</span>}</div><small>{result.ok ? result.status || 'Completed' : result.confirmation_required ? 'Waiting for caller confirmation' : result.error || 'Needs attention'}</small><details><summary>Execution details</summary><pre>{JSON.stringify({ arguments: event.data.arguments, result }, null, 2)}</pre></details></div></div> })}</div> : <div className="trace-empty"><div className="trace-empty-head"><span className="trace-line" /><div><b>Listening for opportunities to help</b><p>Tool calls, confirmations, and results appear here as they happen.</p></div></div><div className="tool-chips">{Object.keys(labels).map(tool => <code key={tool}>{tool}</code>)}</div></div>}<div className="trace-footer"><span className="dot" />SQLite persistence<span>Every action, accounted for.</span></div></div>}
            </section>

            <section className={`panel crm-panel ${summary ? 'has-summary' : ''}`}>
              <div className="panel-heading"><div><span className="panel-heading-icon emerald"><ClipboardList size={15} /></span><h2>Call outcome</h2></div><span className={`mini-badge ${summary ? 'saved-badge' : ''}`}>{summary ? <><Check size={10} strokeWidth={3} />SAVED TO CRM</> : 'AUTO-GENERATED'}</span></div>
              {summary ? <div className="crm-content">
                <div className="crm-person"><span className="crm-avatar">{summary.customer === 'Guest' ? 'G' : summary.customer.split(' ').map(x => x[0]).slice(0, 2).join('')}</span><div><b>{summary.customer}</b><small>{summary.intent.replaceAll('_', ' ')}</small></div><span className={`outcome-status s-${summary.status}`}>{summary.status.replaceAll('_', ' ')}</span></div>
                <div className="crm-fields"><div><span>Latest request</span><p>{summary.request}</p></div><div><span>Next step</span><p>{summary.next_step}</p></div></div>
                {summary.actions.length > 0 && <div className="crm-actions">{summary.actions.map((action, i) => { const ref = actionRef(action); return <div key={i} className={action.ok ? 'ok' : action.confirmation_required ? 'pending' : 'failed'}>{action.ok ? <Check size={12} strokeWidth={3} /> : action.confirmation_required ? <Clock3 size={12} /> : <X size={12} strokeWidth={3} />}<span>{labels[action.tool] || action.tool}</span>{ref && <code className="ref-pill mono">{ref}</code>}<em>{String(action.status || (action.ok ? 'complete' : action.error || 'failed')).replaceAll('_', ' ')}</em></div> })}</div>}
                <div className="crm-meta mono"><span>call …{summary.call_id.slice(-8)}</span><span>{summary.interruptions} barge-in{summary.interruptions === 1 ? '' : 's'}</span></div>
                <div className="crm-buttons">
                  <button className="export-button" onClick={download}><ArrowDownToLine size={14} />Export JSON<ArrowUpRight size={14} /></button>
                  <button className={`copy-button ${copied ? 'done' : ''}`} onClick={() => void copySummary()} title="Copy structured CRM JSON">{copied ? <Check size={14} /> : <Copy size={14} />}{copied ? 'Copied' : 'Copy'}</button>
                </div>
              </div> : <div className="crm-empty"><span className="crm-illustration"><ClipboardList size={24} /><i><Check size={10} strokeWidth={3} /></i></span><div><b>A conversation worth keeping.</b><p>A structured summary, completed actions, and next steps — ready for your CRM.</p></div></div>}
            </section>
          </div>
        </div>

        <section className="scenario-section">
          <div className="section-label"><h2>Give RelayOps a real job.</h2><span>Pick a scenario to start a live conversation<ArrowRight size={13} /></span></div>
          <div className="scenario-grid">{scenarios.map(scenario => <button key={scenario.title} className={`scenario-card c-${scenario.color}`} disabled={busy} onClick={() => void startCall(scenario.prompt)}><span className="scenario-icon"><scenario.icon size={18} /></span><div><b>{scenario.title}</b><p>{scenario.detail}</p><code>“{scenario.prompt}”</code></div><ArrowUpRight size={16} className="sc-arrow" /></button>)}</div>
        </section>
        <footer><span><AudioLines size={13} />RelayOps · Zero hold. Full context.</span><span>Built for the Twilio Voice AI Hackathon<span className="footer-dot">·</span><button onClick={() => setHelp(true)}>How it works<ExternalLink size={11} /></button></span></footer>
      </main>
    </div>
    <Keyboard onEscape={help ? () => setHelp(false) : interruptCall} />
    {help && <div className="modal-backdrop" onClick={() => setHelp(false)}><section role="dialog" aria-modal="true" aria-labelledby="guide-title" className="guide-modal" onClick={e => e.stopPropagation()}><button className="modal-close icon-button" aria-label="Close guide" onClick={() => setHelp(false)}><X size={20} /></button><span className="guide-icon"><AudioLines size={26} /></span><h2 id="guide-title">From hello to handled.</h2><p>Start a demo call and use your microphone or type. Every scenario runs through the same ConversationRelay WebSocket as a real Twilio call.</p><ol><li><b>Try a job.</b> Book tomorrow at 2 PM for Alex Morgan, or check ORD-1042.</li><li><b>Confirm the action.</b> Say “yes” to commit a booking or refund review to SQLite.</li><li><b>Interrupt anytime.</b> Press Barge-in, Esc, or the microphone. Generation stops; only heard speech stays in context.</li><li><b>Try the keypad.</b> 1 books, 2 tracks, 3 refunds, 0 requests a human, # ends the call.</li><li><b>Take the context with you.</b> End the call and export the structured CRM summary.</li></ol><div className="guide-note">Microphone requires localhost or HTTPS and a supported browser. Recognition may use your browser’s speech service. Text is always available. Demo actions use synthetic merchant data; refund requests do not issue money. Browser handoffs are simulated; real phone calls can dial a configured agent with a summary whisper.</div><a href="https://www.twilio.com/docs/voice/conversationrelay" target="_blank" rel="noreferrer">ConversationRelay documentation<ExternalLink size={14} /></a></section></div>}
  </div>
}

function Keyboard({ onEscape }: { onEscape: () => void }) {
  useEffect(() => { const listener = (event: KeyboardEvent) => { if (event.key === 'Escape') onEscape() }; window.addEventListener('keydown', listener); return () => window.removeEventListener('keydown', listener) }, [onEscape])
  return null
}
function Message({ turn, streaming = false }: { turn: Turn; streaming?: boolean }) {
  const user = turn.role === 'user'
  return <div className={`message ${user ? 'user-message' : ''} ${streaming ? 'streaming' : ''} ${turn.interrupted ? 'was-interrupted' : ''}`}><span className={`message-avatar ${user ? 'user-avatar' : ''}`}>{user ? 'You' : <AudioLines size={15} />}</span><div><div className="message-name">{user ? 'Caller' : 'RelayOps'}{!user && <span className="ai-tag">AI CONCIERGE</span>}{streaming && <span className="stream-tag"><span className="dot pulse" />streaming</span>}{turn.interrupted && <small className="interrupted-tag">Interrupted</small>}</div><div className="message-bubble">{turn.text || (turn.interrupted ? 'Playback interrupted before speech.' : '')}{streaming && <i className="typing-caret" />}</div>{!streaming && !user && <small className="delivered"><CheckCheck size={11} />{turn.interrupted ? 'Context updated to heard speech' : 'Response delivered'}</small>}</div></div>
}
function LatencyChart({ values }: { values: number[] }) {
  const recent = values.slice(-16)
  const max = Math.max(...recent, 400)
  return <div className="latency-chart" aria-hidden="true">{Array.from({ length: 16 }, (_, i) => { const v = recent[i - (16 - recent.length)]; return v === undefined ? <i key={i} className="ghost" style={{ height: `${4 + ((i * 7) % 11)}px` }} /> : <i key={i} className={`tier-${tier(v)} ${i === 15 ? 'latest' : ''}`} style={{ height: `${Math.max(5, Math.min(30, (v / max) * 30))}px` }} title={`${Math.round(v)} ms`} /> })}</div>
}
function TwilioMark() {
  return <svg className="twilio-mark" viewBox="0 0 30 30" width="15" height="15" aria-hidden="true"><circle cx="15" cy="15" r="13" fill="none" stroke="currentColor" strokeWidth="3" /><circle cx="11" cy="11" r="2.6" fill="currentColor" /><circle cx="19" cy="11" r="2.6" fill="currentColor" /><circle cx="11" cy="19" r="2.6" fill="currentColor" /><circle cx="19" cy="19" r="2.6" fill="currentColor" /></svg>
}
