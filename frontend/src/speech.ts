// Minimal Web Speech types: browsers expose recognition through an optional vendor prefix.
export interface RecognitionEvent {
  results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }>
}
export interface Recognition {
  lang: string
  continuous: boolean
  interimResults: boolean
  onresult: ((event: RecognitionEvent) => void) | null
  onerror: ((event: { error: string }) => void) | null
  onend: (() => void) | null
  start(): void
  abort(): void
}
declare global {
  interface Window {
    SpeechRecognition?: new () => Recognition
    webkitSpeechRecognition?: new () => Recognition
  }
}

/** Speak incremental sentences, retaining the actual played prefix for Twilio's interrupt event. */
export class VoiceOutput {
  enabled = true
  heard = ''
  private full = ''
  private buffer = ''
  private scheduled = 0
  private epoch = 0
  private startedAt = 0
  get elapsed() { return this.startedAt ? Math.max(0, Math.round(performance.now() - this.startedAt)) : 0 }
  onSpeaking: (value: boolean) => void = () => {}

  begin() { this.stop(); this.full = ''; this.buffer = ''; this.scheduled = 0; this.heard = ''; this.startedAt = 0 }
  push(token: string, last: boolean) {
    this.full += token
    this.buffer += token
    if (!this.enabled || !('speechSynthesis' in window)) return
    const match = this.buffer.match(/^([\s\S]*?[.!?](?:\s|$))/)
    if (match) {
      this.speak(match[1]); this.buffer = this.buffer.slice(match[1].length)
    }
    if (last && this.buffer.trim()) { this.speak(this.buffer); this.buffer = '' }
  }
  private speak(text: string) {
    const offset = this.scheduled
    this.scheduled += text.length
    const epoch = this.epoch
    const utterance = new SpeechSynthesisUtterance(text)
    utterance.lang = 'en-US'; utterance.rate = 1.04
    utterance.onstart = () => { if (epoch === this.epoch) { if (!this.startedAt) this.startedAt = performance.now(); this.onSpeaking(true) } }
    utterance.onboundary = (event) => {
      if (epoch === this.epoch) this.heard = this.full.slice(0, offset + event.charIndex)
    }
    utterance.onend = () => {
      if (epoch !== this.epoch) return
      this.heard = this.full.slice(0, offset + text.length)
      this.onSpeaking(window.speechSynthesis.speaking || window.speechSynthesis.pending)
    }
    utterance.onerror = () => { if (epoch === this.epoch) this.onSpeaking(false) }
    window.speechSynthesis.speak(utterance)
  }
  stop() {
    this.epoch++
    if ('speechSynthesis' in window) window.speechSynthesis.cancel()
    this.buffer = ''; this.onSpeaking(false)
  }
}
