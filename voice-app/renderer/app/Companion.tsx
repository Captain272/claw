import { useCallback, useEffect, useRef, useState } from 'react'
import Waveform from '../widget/Waveform'
import type { OverlayTarget } from '../shared/types'
import { MIC_DEVICE_KEY } from './Settings'
import { appendHistory } from './convoHistory'

// In-window companion: captures the mic IN the app (so it has permission — unlike a
// spawned helper), segments turns with energy VAD, sends each turn to the Claw brain
// (/listen), shows the waveform + your transcript + status, and has the CORE speak the
// reply. Half-duplex: the mic ignores audio while Claw is thinking/speaking.

const BRAIN = 'http://127.0.0.1:8848'
const JOB_POLL_MS = 10_000
const SPEECH_POLL_MS = 200

// ─── Voice ───
// Claw has ONE voice: the core's local neural TTS (kokoro — core/tts.py). This
// window used to run its own window.speechSynthesis, which is why the in-window
// companion sounded robotic and unlike every other path. Now it only tells the
// core what to say, sentence by sentence, as the reply streams in.
const coreSpeak = (text: string, queue = true) =>
  fetch(`${BRAIN}/speak`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ text, queue }),
  }).catch(() => { /* core offline — the transcript still shows the reply */ })

// Barge-in / new turn: kill in-flight speech and drop the queue.
const coreStopSpeech = () =>
  fetch(`${BRAIN}/speak/stop`, { method: 'POST' }).catch(() => { /* ignore */ })

/** Resolves once the core has stopped talking. POST /speak enqueues the utterance
 *  before it returns, so polling right after one can never settle early. */
async function waitForSpeechEnd(): Promise<void> {
  for (;;) {
    await new Promise((r) => setTimeout(r, SPEECH_POLL_MS))
    try {
      const res = await fetch(`${BRAIN}/speak/status`)
      if (!(await res.json()).speaking) return
    } catch {
      return   // core unreachable — never leave the UI stuck on "Speaking…"
    }
  }
}

// Terminal /jobs statuses (Claw Core job registry)
const JOB_DONE = new Set(['done', 'completed', 'complete', 'finished', 'success', 'succeeded'])
const JOB_FAILED = new Set(['error', 'failed', 'cancelled', 'canceled'])

// VAD tuning (mirrors core/companion.py)
const FRAME = 2048
const SILENCE_HANGOVER_MS = 1400   // wait 1.4s of silence before ending a turn — 800ms
                                   // cut people off mid-thought (a natural pause is ~1s)
const MIN_SPEECH_MS = 350
const START_FRAMES = 3
const ENERGY_MARGIN = 2.2
const ABS_FLOOR = 0.008          // RMS floor so dead-silent rooms still gate

type Status = 'idle' | 'listening' | 'thinking' | 'speaking'
type Turn = { role: 'user' | 'claw'; text: string; route?: string }

// ─── Capability discovery (REVAMP §2.3) ───
// One tappable example prompt per lane, shown above the mic bar. The variant
// rotates with the conversation (turn count) so the chips stay fresh; tapping
// a chip runs it through the normal text path (POST /ask).
const CHIP_POOL: { lane: string; prompts: string[] }[] = [
  { lane: 'screen', prompts: ["What's on my screen?", 'Summarize what I’m looking at'] },
  { lane: 'point', prompts: ['Click the compose button', 'Click the search field'] },
  { lane: 'capture', prompts: ['Remember that rent is due on the 1st', 'Remember that I parked on level 3'] },
  { lane: 'agent', prompts: ['Claw agent, research local LLM runtimes', 'Claw agent, research standing desks under $400'] },
  { lane: 'guide', prompts: ['Walk me through cropping a screenshot', 'Walk me through silencing notifications'] },
  { lane: 'think', prompts: ['Think about why my build is failing', 'Figure out why this error happens'] },
  { lane: 'recall', prompts: ['What did I save about rent?', 'What do you remember about my projects?'] },
]

// ─── Integrations, pitched in context (Gap 4) ───
// Claw doesn't dump you in a settings screen. The first time a mail-ish (or
// calendar-ish, …) request is heard, the core (core/integrations.py) says which
// ONE integration is relevant, and we offer it right here in the conversation:
// "Connect Gmail to Claw" — Yes / Not now / No, plus three value chips.
// Every suppression rule (declined = forever, snoozed = N days, once per session,
// cooldown on an ignored card) lives in the core and is persisted there, so the
// card cannot come back to nag.
type Requirement = { kind: string; value: string; ok: boolean; hint: string }
type Integration = {
  key: string
  name: string
  pitch: string
  blurb: string
  chips: string[]
  status: string
  connected: boolean
  mcp_server?: string | null
  requirements: Requirement[]
  missing: Requirement[]
  setup_cmd?: string | null
  note?: string | null
}
/** What POST /integrations/{key}/connect returns. `ok` is the ONLY thing that
 *  may render a connected state — a card never claims a connection the core
 *  didn't actually make (it verifies against OpenClaw's own MCP config). */
type ConnectResult = Integration & { ok: boolean; message: string; next_steps: string[] }

// First-success toasts: the first time each lane fires, teach an ADJACENT
// capability via the buddy bubble + an in-window toast. Seen lanes persist
// in localStorage so each tip shows exactly once, ever.
const SEEN_LANES_KEY = 'claw_seen_lanes'
const LANE_TIPS: Record<string, string> = {
  fast: 'I can also see your screen — try “What’s on my screen?”',
  screen: 'I can point and click too — try “Click the compose button.”',
  point: 'I can walk you through anything — try “Walk me through…”',
  guide: 'I can remember things for you — try “Remember that…”',
  capture: 'Saved. Ask me later with “What did I save about…”',
  recall: 'For deeper reasoning, say “Think about why…” — I’ll use tools and take a moment.',
  think: 'For background jobs, say “Claw agent, research…” — I’ll ping you when it’s done.',
  research: 'For long jobs, say “Claw agent, research…” — I’ll ping you when it’s done.',
  agent: 'While I work on that, ask “What’s on my screen?” anytime.',
  status: 'Try “Walk me through…” — I can guide you step by step.',
}

export default function Companion({ triggerSignal }: { triggerSignal?: number }) {
  const [status, setStatus] = useState<Status>('idle')
  const [turns, setTurns] = useState<Turn[]>([])
  const [draft, setDraft] = useState('')          // typed command (mic-free path)
  const [error, setError] = useState<string | null>(null)
  const [analyser, setAnalyser] = useState<AnalyserNode | null>(null)
  // Brain (Claw Core) liveness — pushed from the main process every ~15s.
  // null = not reported yet (don't flash "offline" before the first poll).
  const [brainOnline, setBrainOnline] = useState<boolean | null>(null)

  const statusRef = useRef<Status>('idle')
  const streamRef = useRef<MediaStream | null>(null)
  const ctxRef = useRef<AudioContext | null>(null)
  const procRef = useRef<ScriptProcessorNode | null>(null)
  const historyRef = useRef<{ role: string; content: string }[]>([])
  const scrollRef = useRef<HTMLDivElement>(null)

  // VAD accumulation state
  const bufRef = useRef<Float32Array[]>([])
  const speakingRef = useRef(false)
  const speechFramesRef = useRef(0)
  const silenceMsRef = useRef(0)
  const floorRef = useRef<number | null>(null)
  const calibFramesRef = useRef<number[]>([])

  const setS = (s: Status) => { statusRef.current = s; setStatus(s) }

  // ─── Buddy state feed ───
  // Mirror the companion loop into the cursor buddy character. The last reply
  // rides along with 'speaking' so the buddy's speech bubble shows the answer.
  const lastReplyRef = useRef<string>('')
  useEffect(() => {
    window.electronAPI?.buddy?.setState(status, status === 'speaking' ? lastReplyRef.current : undefined)
  }, [status])

  // ─── Agent job tracking ───
  // When a /listen response routes to "agent" with a job_id, poll GET /jobs
  // every 10s until that job reaches a terminal status, then make the buddy
  // celebrate. Interval only runs while jobs are pending.
  const pendingJobsRef = useRef<Set<string>>(new Set())
  const jobPollRef = useRef<ReturnType<typeof setInterval> | null>(null)

  const pollJobs = useCallback(async () => {
    try {
      const res = await fetch(`${BRAIN}/jobs`)
      const data = await res.json()
      for (const job of (data.jobs || []) as { id: string; query?: string; status?: string }[]) {
        if (!pendingJobsRef.current.has(String(job.id))) continue
        const st = (job.status || '').toLowerCase()
        if (JOB_DONE.has(st)) {
          pendingJobsRef.current.delete(String(job.id))
          window.electronAPI?.buddy?.setState('celebrating', `Agent finished: ${job.query || 'your task'}`)
        } else if (JOB_FAILED.has(st)) {
          pendingJobsRef.current.delete(String(job.id)) // no celebration for failures
        }
      }
    } catch { /* brain offline — keep polling; claw:health drives the buddy's error state */ }
    if (pendingJobsRef.current.size === 0 && jobPollRef.current) {
      clearInterval(jobPollRef.current)
      jobPollRef.current = null
    }
  }, [])

  const trackJob = useCallback((jobId: string) => {
    pendingJobsRef.current.add(String(jobId))
    if (!jobPollRef.current) jobPollRef.current = setInterval(pollJobs, JOB_POLL_MS)
  }, [pollJobs])

  useEffect(() => () => {
    if (jobPollRef.current) clearInterval(jobPollRef.current)
  }, [])

  // ─── First-success lane toasts ───
  const [toast, setToast] = useState<string | null>(null)
  const toastTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const seenLanesRef = useRef<Set<string>>((() => {
    try { return new Set<string>(JSON.parse(localStorage.getItem(SEEN_LANES_KEY) || '[]')) }
    catch { return new Set<string>() }
  })())

  const noteLaneSuccess = useCallback((route?: string) => {
    if (!route || seenLanesRef.current.has(route)) return
    seenLanesRef.current.add(route)
    try { localStorage.setItem(SEEN_LANES_KEY, JSON.stringify([...seenLanesRef.current])) } catch { /* ignore */ }
    const tip = LANE_TIPS[route]
    if (!tip) return
    setToast(tip)
    // The cursor buddy teaches it too — same state, just with bubble text.
    window.electronAPI?.buddy?.setState(statusRef.current, tip)
    if (toastTimer.current) clearTimeout(toastTimer.current)
    toastTimer.current = setTimeout(() => setToast(null), 8_000)
  }, [])

  useEffect(() => () => {
    if (toastTimer.current) clearTimeout(toastTimer.current)
  }, [])

  // ─── Integration pitch card ───
  // One card at a time, offered by the core after a relevant utterance. The core
  // owns every "don't nag" rule; the UI just shows what it's handed and reports
  // the answer back.
  const [pitch, setPitch] = useState<Integration | null>(null)
  const [connectResult, setConnectResult] = useState<ConnectResult | null>(null)
  const [connecting, setConnecting] = useState(false)
  const pitchRef = useRef<Integration | null>(null)
  // One session = one window run. The core won't re-offer the same integration
  // within it, whatever the user does (including ignoring the card).
  const sessionIdRef = useRef<string>(
    (globalThis.crypto?.randomUUID?.() ?? String(Date.now())),
  )

  const probeIntegration = useCallback(async (utterance: string) => {
    if (!utterance || pitchRef.current) return   // never stack two cards
    try {
      const res = await fetch(`${BRAIN}/integrations/relevant`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ text: utterance, session_id: sessionIdRef.current }),
      })
      if (!res.ok) return          // older core without the router — just no card
      const data = await res.json()
      if (data?.integration) {
        pitchRef.current = data.integration
        setPitch(data.integration)
        setConnectResult(null)
      }
    } catch { /* core offline — a missing pitch card is never worth an error */ }
  }, [])

  const dismissPitch = useCallback(() => {
    pitchRef.current = null
    setPitch(null)
    setConnectResult(null)
    setConnecting(false)
  }, [])

  /** Yes — ask the core to REALLY connect it (register the toolset with the
   *  OpenClaw brain). The card then shows exactly what the core reports: wired
   *  up, or precisely what's still missing. It never invents a tick. */
  const acceptPitch = useCallback(async (key: string) => {
    setConnecting(true)
    try {
      const res = await fetch(`${BRAIN}/integrations/${key}/connect`, { method: 'POST' })
      setConnectResult(await res.json())
    } catch (e) {
      setConnectResult({
        ...(pitchRef.current as Integration),
        ok: false,
        message: `Couldn’t reach Claw Core to set that up: ${e instanceof Error ? e.message : e}`,
        next_steps: [],
      })
    } finally {
      setConnecting(false)
    }
  }, [])

  /** Not now (snooze N days) / No (never). Both persist in the core. */
  const refusePitch = useCallback((key: string, action: 'snooze' | 'decline') => {
    fetch(`${BRAIN}/integrations/${key}/${action}`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: '{}',
    }).catch(() => { /* worst case it's offered once more next run */ })
    dismissPitch()
  }, [dismissPitch])

  // ─── The pitch belongs in the CAPSULE, not in this tab ───
  // It used to render inside the Companion, which meant it only existed if you
  // happened to be looking at that tab — an alert you have to go and find is not
  // an alert. The notch island is always on screen, so it goes there, and this
  // window keeps the card only as the fallback when the island is switched off
  // (Settings → presence: menu-bar pill / buddy-only).
  const [notchIsLive, setNotchIsLive] = useState(false)

  useEffect(() => {
    window.electronAPI?.getPresenceMode?.()
      .then((m: string) => setNotchIsLive(m === 'notch'))
      .catch(() => { /* older main — fall back to the in-window card */ })
  }, [])

  useEffect(() => {
    if (!notchIsLive || !pitch) return
    window.electronAPI?.notch?.ask({
      id: `integration:${pitch.key}`,
      title: `Connect ${pitch.name} to Claw`,
      body: pitch.pitch,
      chips: pitch.chips,
      actions: [
        { id: 'yes', label: 'Yes', kind: 'primary' },
        { id: 'snooze', label: 'Not now', kind: 'secondary' },
        { id: 'decline', label: 'No', kind: 'quiet' },
      ],
    })
  }, [notchIsLive, pitch])

  useEffect(() => {
    window.electronAPI?.notch?.onAnswer(({ id, action }) => {
      if (!id.startsWith('integration:')) return
      const key = id.slice('integration:'.length)
      if (action === 'yes') {
        acceptPitch(key)          // the RESULT still lands in-window: a connection
        return                    // that half-worked needs room to say what's missing
      }
      refusePitch(key, action === 'decline' ? 'decline' : 'snooze')
    })
    return () => window.electronAPI?.removeAllListeners?.('notch:answer')
  }, [acceptPitch, refusePitch])

  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight
  }, [turns, status, pitch, connectResult])

  const brainOnlineRef = useRef<boolean | null>(null)
  useEffect(() => {
    window.electronAPI?.onClawHealth?.((healthy) => {
      brainOnlineRef.current = healthy
      setBrainOnline(healthy)
      // Brain died mid-turn: never leave the UI stuck on "Thinking…" while the
      // offline pill + napping buddy say the opposite.
      if (!healthy && statusRef.current === 'thinking') setS('listening')
      if (healthy) setError((e) => (e && e.startsWith('Claw Core is offline') ? null : e))
    })
    return () => window.electronAPI?.removeAllListeners?.('claw:health')
  }, [])

  const sendTurn = useCallback(async (wav: Blob) => {
    // Known-offline: don't pretend to think — surface it and keep listening.
    if (brainOnlineRef.current === false) {
      setError('Claw Core is offline — replies will resume once it\u2019s back.')
      return
    }
    await coreStopSpeech()   // a new turn supersedes anything Claw was still saying
    setS('thinking')
    try {
      const fd = new FormData()
      fd.append('audio', wav, 'turn.wav')
      fd.append('speak', 'false')   // we drive the core voice per sentence (POST /speak)
      fd.append('stream', 'true')   // NDJSON: transcript → delta* → final
      fd.append('history', JSON.stringify(historyRef.current.slice(-12)))
      // Attach a screenshot so "what's on my screen?" reaches the vision lane.
      // Best-effort: no image (e.g. screen-recording denied) just means the
      // core answers from text, exactly as before.
      const shot = await window.electronAPI?.captureScreen?.()
      if (shot) fd.append('image', b64ToBlob(shot, 'image/png'), 'screen.png')
      // STT + a slow lane can take ~30s; a hung socket must not stick "Thinking…"
      const res = await fetch(`${BRAIN}/listen`, {
        method: 'POST', body: fd, signal: AbortSignal.timeout(120_000),
      })
      if (!res.body) throw new Error('empty response body')

      // ── speak-while-generating ──
      // Text arrives as deltas; every completed sentence is handed to the core
      // voice IMMEDIATELY, so Claw starts talking after the FIRST sentence while
      // the model is still writing the rest — not after the whole reply lands.
      let streamed = ''          // reply text received so far
      let spokenUpTo = 0         // chars already handed to the core voice
      let bubbleOpen = false     // live claw bubble exists in the transcript

      // The sentences must reach the core IN ORDER, so chain the POSTs — two of
      // them in flight at once could land out of order and scramble the queue.
      let speechChain: Promise<unknown> = Promise.resolve()
      const enqueueSpeak = (text: string) => {
        speechChain = speechChain.then(() => coreSpeak(text, true))
      }
      const speakChunk = (text: string) => {
        if (statusRef.current === 'thinking') {
          lastReplyRef.current = text   // buddy bubble shows speech as it starts
          setS('speaking')
        }
        enqueueSpeak(text)   // queued: plays behind the previous sentence, no overlap
      }
      const flushSentences = (force = false) => {
        const unspoken = streamed.slice(spokenUpTo)
        if (force) {
          if (unspoken.trim()) speakChunk(unspoken.trim())
          spokenUpTo = streamed.length
          return
        }
        // up to the last COMPLETED sentence — punctuation followed by whitespace
        // (the trailing space keeps decimals like "3.5" unspoken until done)
        const re = /[.!?…][)"'\u201d]*\s+/g
        let end = -1
        for (let m = re.exec(unspoken); m; m = re.exec(unspoken)) end = m.index + m[0].length
        if (end > 0) {
          const chunk = unspoken.slice(0, end).trim()
          if (chunk) speakChunk(chunk)
          spokenUpTo += end
        }
      }
      const showPartial = (text: string) => {
        setTurns((t) => {
          const next = [...t]
          if (bubbleOpen) next[next.length - 1] = { ...next[next.length - 1], text }
          else { next.push({ role: 'claw', text }); bubbleOpen = true }
          return next
        })
      }

      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buf = ''
      let final: any = null   // eslint-disable-line @typescript-eslint/no-explicit-any
      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        buf += decoder.decode(value, { stream: true })
        let nl
        while ((nl = buf.indexOf('\n')) >= 0) {
          const raw = buf.slice(0, nl).trim()
          buf = buf.slice(nl + 1)
          if (!raw) continue
          const ev = JSON.parse(raw)
          if (ev.type === 'transcript') {
            setTurns((t) => [...t, { role: 'user', text: String(ev.transcript).trim() }])
            appendHistory('user', String(ev.transcript).trim())
          } else if (ev.type === 'meta' && ev.think_ack) {
            // Think lane: speak the ack while the model works — stay in "thinking".
            enqueueSpeak(String(ev.think_ack))
          } else if (ev.type === 'delta') {
            streamed += ev.text || ''
            showPartial(streamed.trim())
            flushSentences()
          } else if (ev.type === 'final') {
            final = ev
          }
        }
      }

      const data = final || {}
      const said = (data.transcript || '').trim()
      if (!said) { setS('listening'); return }   // heard noise, not speech

      // Guide/point lanes: `targets` are the real UI elements Claw resolved (SCREEN
      // coords). A w/h means a true Accessibility frame — the overlay boxes it; a
      // bare x/y is a vision point — the overlay rings it. `point` is the legacy
      // single target, kept as the fallback.
      if (Array.isArray(data.targets) && data.targets.length > 0) {
        window.electronAPI?.overlay?.highlight({
          targets: data.targets.map((t: OverlayTarget) => ({
            ...t,
            label: t.label || firstStepLabel(data.answer || data.speak || streamed)
          }))
        })
      } else if (data.point && typeof data.point.x === 'number' && typeof data.point.y === 'number') {
        window.electronAPI?.overlay?.highlight({
          x: data.point.x,
          y: data.point.y,
          label: firstStepLabel(data.answer || data.speak || streamed)
        })
      }

      // Agent lane: remember the job id and poll /jobs until it completes,
      // then the buddy celebrates.
      if (data.route === 'agent' && data.job_id) {
        trackJob(String(data.job_id))
      }

      const reply = (streamed || data.speak || data.answer || '').trim()
      if (!reply) { setS('listening'); return }

      // settle the claw bubble: final text + lane tag
      setTurns((t) => {
        const next = [...t]
        const turn = { role: 'claw' as const, text: reply, route: data.route }
        if (bubbleOpen) next[next.length - 1] = turn
        else next.push(turn)
        return next
      })
      historyRef.current.push({ role: 'user', content: said })
      historyRef.current.push({ role: 'assistant', content: data.answer || reply })
      lastReplyRef.current = reply   // buddy speech bubble text
      noteLaneSuccess(data.route)    // first time this lane fired? teach an adjacent one
      probeIntegration(said)         // mail-ish? the core offers Gmail — once, ever

      if (streamed) {
        flushSentences(true)      // speak whatever trails the last sentence break
        await speechChain         // every sentence is now queued in the core
        await waitForSpeechEnd()  // …and the core has finished saying them
        setS(streamRef.current ? 'listening' : 'idle')
      } else {
        await speak(reply)        // non-fast lanes arrive whole — speak as before
      }
    } catch (e) {
      setError(`brain unreachable: ${e instanceof Error ? e.message : e}`)
      setS('listening')
    }
  }, [trackJob, noteLaneSuccess, probeIntegration])

  // Whole-utterance speech (greeting, non-streaming lanes, chip replies).
  // After speech: back to 'listening' if the mic session is live, else idle
  // (chip-triggered text asks can run without a mic session).
  const speak = useCallback(async (text: string) => {
    setS('speaking')
    try {
      await coreSpeak(text, false)   // queue:false = interrupt anything in flight
      await waitForSpeechEnd()
    } catch { /* core offline — settle anyway */ }
    setS(streamRef.current ? 'listening' : 'idle')
  }, [])

  // ─── Text path (capability chips) ───
  // Same brain, same rendering + TTS — just typed instead of spoken. POSTs
  // /ask {text, speak:false} (the renderer speaks with the OS voice, exactly
  // like the audio path).
  const sendText = useCallback(async (text: string) => {
    if (statusRef.current === 'thinking' || statusRef.current === 'speaking') return
    if (brainOnlineRef.current === false) {
      setError('Claw Core is offline — replies will resume once it’s back.')
      return
    }
    setError(null)
    setTurns((t) => [...t, { role: 'user', text }])
    appendHistory('user', text)
    setS('thinking')
    try {
      const res = await fetch(`${BRAIN}/ask`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ text, speak: false }),
        signal: AbortSignal.timeout(120_000),
      })
      const data = await res.json()

      // Same post-processing as the audio path: tutor highlight, agent jobs.
      if (Array.isArray(data.targets) && data.targets.length > 0) {
        window.electronAPI?.overlay?.highlight({
          targets: data.targets.map((t: OverlayTarget) => ({
            ...t,
            label: t.label || firstStepLabel(data.answer || data.speak || '')
          }))
        })
      } else if (data.point && typeof data.point.x === 'number' && typeof data.point.y === 'number') {
        window.electronAPI?.overlay?.highlight({
          x: data.point.x,
          y: data.point.y,
          label: firstStepLabel(data.answer || data.speak || '')
        })
      }
      if (data.route === 'agent' && data.job_id) trackJob(String(data.job_id))

      const reply = (data.speak || data.answer || '').trim()
      if (!reply) { setS(streamRef.current ? 'listening' : 'idle'); return }

      setTurns((t) => [...t, { role: 'claw', text: reply, route: data.route }])
      appendHistory('claw', reply, data.route)
      historyRef.current.push({ role: 'user', content: text })
      historyRef.current.push({ role: 'assistant', content: data.answer || reply })
      lastReplyRef.current = reply
      noteLaneSuccess(data.route)
      probeIntegration(text)   // typed asks can be mail-ish too
      speak(reply)
    } catch (e) {
      setError(`brain unreachable: ${e instanceof Error ? e.message : e}`)
      setS(streamRef.current ? 'listening' : 'idle')
    }
  }, [trackJob, noteLaneSuccess, speak, probeIntegration])

  const onFrame = useCallback((input: Float32Array) => {
    // Half-duplex: ignore mic unless we're actively listening
    if (statusRef.current !== 'listening') return

    let sum = 0
    for (let i = 0; i < input.length; i++) sum += input[i] * input[i]
    const rms = Math.sqrt(sum / input.length)

    // calibrate noise floor from the first ~10 frames
    if (floorRef.current === null) {
      calibFramesRef.current.push(rms)
      if (calibFramesRef.current.length >= 10) {
        const med = [...calibFramesRef.current].sort((a, b) => a - b)[5]
        floorRef.current = Math.max(med * ENERGY_MARGIN, ABS_FLOOR)
      }
      return
    }
    const loud = rms > floorRef.current
    const frameMs = (input.length / (ctxRef.current?.sampleRate || 48000)) * 1000

    if (!speakingRef.current) {
      if (loud) {
        speechFramesRef.current++
        bufRef.current.push(new Float32Array(input))
        if (speechFramesRef.current >= START_FRAMES) speakingRef.current = true
      } else {
        speechFramesRef.current = 0
        bufRef.current = []
      }
    } else {
      bufRef.current.push(new Float32Array(input))
      silenceMsRef.current = loud ? 0 : silenceMsRef.current + frameMs
      if (silenceMsRef.current >= SILENCE_HANGOVER_MS) {
        const frames = bufRef.current
        const totalMs = frames.length * frameMs
        // reset for next turn
        bufRef.current = []
        speakingRef.current = false
        speechFramesRef.current = 0
        silenceMsRef.current = 0
        if (totalMs >= MIN_SPEECH_MS) {
          const wav = encodeWav(frames, ctxRef.current!.sampleRate)
          sendTurn(wav)
        }
      }
    }
  }, [sendTurn])

  const start = useCallback(async () => {
    if (statusRef.current !== 'idle') return
    setError(null)
    setTurns([])
    historyRef.current = []
    floorRef.current = null
    calibFramesRef.current = []
    bufRef.current = []
    speakingRef.current = false
    try {
      // Honour the mic chosen in Settings. It used to be ignored here entirely —
      // the picker set component state and nothing read it — so Claw always
      // listened through whatever macOS happened to call the default, which on a
      // Mac mini can be a virtual device (BlackHole, Camo) that hears nothing.
      // `ideal` rather than `exact`: if that mic has since been unplugged we fall
      // back to the default instead of throwing and going deaf.
      const micId = localStorage.getItem(MIC_DEVICE_KEY) || ''
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: micId ? { deviceId: { ideal: micId }, sampleRate: 16000 } : { sampleRate: 16000 },
      })
      streamRef.current = stream
      const ctx = new AudioContext()
      ctxRef.current = ctx
      const source = ctx.createMediaStreamSource(stream)
      const an = ctx.createAnalyser()
      an.fftSize = 128
      source.connect(an)
      setAnalyser(an)
      const proc = ctx.createScriptProcessor(FRAME, 1, 1)
      proc.onaudioprocess = (e) => onFrame(e.inputBuffer.getChannelData(0))
      source.connect(proc)
      proc.connect(ctx.destination)
      procRef.current = proc
      setS('listening')
      speak("I'm listening.")   // greet + sets speaking then back to listening
    } catch (e) {
      setError(`mic error: ${e instanceof Error ? e.message : e}`)
      setS('idle')
    }
  }, [onFrame, speak])

  const stop = useCallback(() => {
    coreStopSpeech()   // barge-in: Claw goes quiet immediately
    procRef.current?.disconnect()
    procRef.current = null
    streamRef.current?.getTracks().forEach((t) => t.stop())
    streamRef.current = null
    ctxRef.current?.close()
    ctxRef.current = null
    setAnalyser(null)
    setS('idle')
  }, [])

  // The global hotkey (or external toggle) flips the session
  const firstTrigger = useRef(true)
  useEffect(() => {
    if (firstTrigger.current) { firstTrigger.current = false; return }
    statusRef.current === 'idle' ? start() : stop()
  }, [triggerSignal])  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => () => stop(), [stop])  // cleanup on unmount

  const running = status !== 'idle'
  const statusLabel = {
    idle: 'Tap to start talking',
    listening: 'Listening…',
    thinking: 'Thinking…',
    speaking: 'Speaking…',
  }[status]

  return (
    <div className="flex flex-col h-full">
      <div className="flex items-center gap-2.5 mb-1">
        <h1 className="font-display text-[22px] font-extrabold text-ink">Companion</h1>
        {brainOnline === false && (
          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-ink-07 border border-border">
            <span className="w-[6px] h-[6px] rounded-full bg-red-500" />
            <span className="text-[10px] font-semibold text-ink-60 uppercase tracking-wide">brain offline</span>
          </span>
        )}
      </div>
      <p className="text-[12px] text-ink-60 mb-5">
        {brainOnline === false
          ? 'Claw Core isn’t running — start it to talk. The mic still works, but replies won’t.'
          : 'Hands-free conversation — start once, then just talk.'}
      </p>

      {/* transcript */}
      <div ref={scrollRef} className="flex-1 overflow-y-auto flex flex-col rounded-xl bg-surface-2 border border-border p-4 mb-3 min-h-[140px]">
        {turns.length === 0 && !running && (
          <div className="flex-1 flex items-center justify-center text-[13px] text-ink-35">
            Press the button (or ⌃⌥D) and say something.
          </div>
        )}
        {/* mt-auto bottom-anchors the thread (iMessage-style) so a two-line
            exchange sits just above the mic bar instead of stranding a big empty
            box under it. Unlike justify-end, this doesn't clip once it overflows. */}
        <div className="mt-auto space-y-3">
          {turns.map((t, i) => (
            <div key={i} className={`flex ${t.role === 'user' ? 'justify-end' : 'justify-start'}`}>
              <div className={`max-w-[80%] px-3 py-2 rounded-2xl text-[13px] leading-snug ${
                t.role === 'user' ? 'bg-dark text-white' : 'bg-cream border border-border text-ink'}`}>
                {t.text}
                {t.role === 'claw' && t.route && (
                  <span className="ml-2 text-[9px] uppercase tracking-wide text-ink-35">{t.route}</span>
                )}
              </div>
            </div>
          ))}
          {status === 'thinking' && (
            <div className="flex justify-start"><div className="px-3 py-2 rounded-2xl bg-cream border border-border text-ink-35 text-[13px]">…</div></div>
          )}
          {/* Integration pitch — offered in the flow of the conversation, right
              under the reply that made it relevant. Never on a timer, never twice. */}
          {/* The ASK lives in the notch capsule when the island is on — an alert
              you have to open a tab to find isn't an alert. This in-window card
              is the fallback (island switched off), and it ALSO comes back once
              there's a RESULT: a connection that only half-worked has to explain
              exactly what's still missing, and that doesn't fit in a capsule. */}
          {pitch && (!notchIsLive || connectResult || connecting) && (
            <div className="flex justify-start">
              <IntegrationCard
                integration={pitch}
                result={connectResult}
                busy={connecting}
                onYes={() => acceptPitch(pitch.key)}
                onSnooze={() => refusePitch(pitch.key, 'snooze')}
                onNo={() => refusePitch(pitch.key, 'decline')}
                onDismiss={dismissPitch}
              />
            </div>
          )}
        </div>
      </div>

      {error && <p className="text-[12px] text-red-600 mb-3">{error}</p>}

      {/* first-success toast — teaches an adjacent capability, once per lane */}
      {toast && (
        <div className="mb-3 animate-fade-up-in">
          <div className="inline-block px-3.5 py-2 rounded-xl bg-[#0E0E10] border border-white/10 shadow-lg">
            <p className="text-[12px] leading-snug text-white/90">
              <span className="font-semibold text-white">New trick</span>
              <span className="text-white/50"> — </span>
              {toast}
            </p>
          </div>
        </div>
      )}

      {/* capability chips — tappable example prompts, one per lane (rotates
          with the conversation). Tapping runs the normal text path. */}
      <div className="flex gap-1.5 mb-3">
        {/* THREE at a time, one row. The window rotates through the pool as the
            conversation advances, so every lane still gets taught — showing all
            seven wrapped onto three rows and ate the panel. */}
        {Array.from({ length: 3 }, (_, i) => CHIP_POOL[(turns.length + i) % CHIP_POOL.length]).map(({ lane, prompts }) => {
          const text = prompts[turns.length % prompts.length]
          return (
            <button
              key={lane}
              onClick={() => sendText(text)}
              disabled={status === 'thinking' || status === 'speaking' || brainOnline === false}
              className="titlebar-no-drag min-w-0 flex-1 truncate px-3 py-1.5 rounded-full bg-surface-2 border border-border text-[11.5px] font-medium text-ink-60 hover:text-ink hover:border-border-md hover:shadow-sm transition-all duration-150 disabled:opacity-40 disabled:cursor-not-allowed"
              title={`Try the ${lane} lane — ${text}`}
            >
              {text}
            </button>
          )
        })}
      </div>

      {/* typed input — the mic-free path. Voice mangles names, numbers and non-English
          words (STT); typing is exact. Enter (or Send) runs the normal text path. */}
      <form
        onSubmit={(e) => {
          e.preventDefault()
          const t = draft.trim()
          if (t) { sendText(t); setDraft('') }
        }}
        className="flex gap-2 mb-3"
      >
        <input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="Type a command — exact, no mishearing…"
          disabled={status === 'thinking' || status === 'speaking' || brainOnline === false}
          className="titlebar-no-drag flex-1 min-w-0 px-3.5 py-2 rounded-full bg-surface-2 border border-border text-[13px] text-ink placeholder:text-ink-35 focus:outline-none focus:border-border-md transition-colors disabled:opacity-40"
        />
        <button
          type="submit"
          disabled={!draft.trim() || status === 'thinking' || status === 'speaking' || brainOnline === false}
          className="titlebar-no-drag px-4 py-2 rounded-full bg-accent text-white text-[13px] font-semibold hover:opacity-90 transition-opacity disabled:opacity-40 disabled:cursor-not-allowed"
        >
          Send
        </button>
      </form>

      {/* control bar: mic button + waveform + status */}
      <div className="flex items-center gap-4 rounded-xl bg-cream-mid border border-border p-4">
        <button
          onClick={running ? stop : start}
          className={`titlebar-no-drag w-14 h-14 rounded-full flex items-center justify-center transition-all shadow-sm ${
            running ? 'bg-dark text-white scale-105' : 'bg-surface-2 text-ink hover:bg-ink-07'}`}
          aria-label={running ? 'Stop' : 'Start'}
        >
          {running ? <StopIcon /> : <MicIcon />}
        </button>

        <div className="flex-1">
          <div className="flex items-center gap-2 mb-1">
            <span className={`w-2 h-2 rounded-full ${
              status === 'listening' ? 'bg-green-500 animate-pulse'
              : status === 'thinking' ? 'bg-amber-500 animate-pulse'
              : status === 'speaking' ? 'bg-blue-500 animate-pulse' : 'bg-ink-35'}`} />
            <span className="text-[12px] font-medium text-ink">{statusLabel}</span>
          </div>
          <div className="h-[24px]">
            {analyser && status === 'listening'
              ? <Waveform analyserNode={analyser} color="rgba(26,23,20,0.6)" width={260} height={24} />
              : <div className="text-[11px] text-ink-35">{running ? 'mic paused while Claw replies' : 'idle'}</div>}
          </div>
        </div>
      </div>
    </div>
  )
}

// ── Integration pitch card ──
// Three states, and only the core decides which:
//   ask        — the pitch + three value chips + Yes / Not now / No
//   connected  — ONLY when the core really registered the toolset with the
//                OpenClaw brain and read it back from OpenClaw's own MCP config
//   needs setup— "Yes" was honest about what's still missing (OAuth, a token…),
//                with the exact command to run. No fake tick, ever.
function IntegrationCard({ integration, result, busy, onYes, onSnooze, onNo, onDismiss }: {
  integration: Integration
  result: ConnectResult | null
  busy: boolean
  onYes: () => void
  onSnooze: () => void
  onNo: () => void
  onDismiss: () => void
}) {
  const connected = !!(result?.ok && result.connected)
  const title = result
    ? (connected ? `${integration.name} is connected` : `${integration.name} isn’t connected yet`)
    : integration.pitch

  return (
    <div className="w-[92%] rounded-2xl bg-cream border border-border shadow-sm p-3.5 animate-fade-up-in">
      <div className="flex items-start gap-2.5">
        <span className={`shrink-0 mt-[1px] w-6 h-6 rounded-full flex items-center justify-center border ${
          connected ? 'bg-success-soft border-success/30 text-success' : 'bg-surface-2 border-border text-ink-60'}`}>
          {connected ? <CheckIcon /> : <PlugIcon />}
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-[13px] font-semibold text-ink leading-snug">{title}</p>
          <p className="text-[11.5px] text-ink-60 leading-snug mt-0.5">
            {result ? result.message : integration.blurb}
          </p>
        </div>
      </div>

      {/* the ask */}
      {!result && (
        <>
          {/* value chips — what connecting would actually unlock */}
          <div className="flex flex-wrap gap-1.5 mt-2.5">
            {integration.chips.map((chip) => (
              <span
                key={chip}
                className="px-2.5 py-1 rounded-full bg-surface-2 border border-border text-[10.5px] font-medium text-ink-60"
              >
                {chip}
              </span>
            ))}
          </div>
          <div className="flex items-center gap-1.5 mt-3">
            <button
              onClick={onYes}
              disabled={busy}
              className="titlebar-no-drag px-3.5 py-1.5 rounded-full bg-accent text-white text-[11.5px] font-semibold hover:opacity-90 transition-opacity duration-150 disabled:opacity-40 disabled:cursor-not-allowed"
            >
              {busy ? 'Connecting…' : 'Yes'}
            </button>
            <button
              onClick={onSnooze}
              disabled={busy}
              className="titlebar-no-drag px-3.5 py-1.5 rounded-full bg-surface-2 border border-border text-[11.5px] font-medium text-ink-60 hover:text-ink hover:border-border-md hover:shadow-sm transition-all duration-150 disabled:opacity-40"
            >
              Not now
            </button>
            <button
              onClick={onNo}
              disabled={busy}
              className="titlebar-no-drag px-3.5 py-1.5 rounded-full text-[11.5px] font-medium text-ink-35 hover:text-ink-60 transition-colors duration-150 disabled:opacity-40"
            >
              No
            </button>
          </div>
        </>
      )}

      {/* the answer — connected, or exactly what's still missing */}
      {result && (
        <>
          {result.next_steps.length > 0 && (
            <ol className="mt-2.5 space-y-1.5">
              {result.next_steps.map((step, i) => {
                const cmd = step.startsWith('Then run: ') ? step.slice('Then run: '.length) : null
                return (
                  <li key={i} className="flex gap-2 text-[11.5px] text-ink-60 leading-snug">
                    <span className="shrink-0 mt-[1px] w-4 h-4 rounded-full bg-ink-07 text-ink-60 text-[9px] font-semibold flex items-center justify-center">
                      {i + 1}
                    </span>
                    {cmd ? (
                      <code className="min-w-0 flex-1 px-2 py-1 rounded-lg bg-surface-2 border border-border font-mono text-[10.5px] text-ink overflow-x-auto whitespace-pre">
                        {cmd}
                      </code>
                    ) : (
                      <span className="min-w-0">{step}</span>
                    )}
                  </li>
                )
              })}
            </ol>
          )}
          <div className="flex items-center gap-1.5 mt-3">
            <button
              onClick={onDismiss}
              className="titlebar-no-drag px-3.5 py-1.5 rounded-full bg-surface-2 border border-border text-[11.5px] font-medium text-ink-60 hover:text-ink hover:border-border-md hover:shadow-sm transition-all duration-150"
            >
              {connected ? 'Nice' : 'Got it'}
            </button>
          </div>
        </>
      )}
    </div>
  )
}

// ── helpers ──

/** First words of the answer's step 1 — used as the overlay highlight caption.
 *  Prefers a line that looks like a first step ("1. …", "Step 1: …"); falls
 *  back to the first sentence. Truncated to keep the caption one line. */
function firstStepLabel(answer: string, max = 60): string | undefined {
  if (!answer) return undefined
  const lines = answer.split('\n').map((l) => l.trim()).filter(Boolean)
  let step = lines.find((l) => /^(step\s*1\b|1[.):])/i.test(l))
  if (step) {
    step = step.replace(/^(step\s*1\s*[:.)-]?\s*|1\s*[.):]\s*)/i, '')
  } else {
    step = (lines[0] || '').split(/(?<=[.!?])\s+/)[0]
  }
  step = step.trim()
  if (!step) return undefined
  return step.length > max ? `${step.slice(0, max - 1)}…` : step
}

/** Decode a base64 PNG (from the main-process screen capture) into a Blob. */
function b64ToBlob(b64: string, type: string): Blob {
  const bin = atob(b64)
  const bytes = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
  return new Blob([bytes], { type })
}

function encodeWav(frames: Float32Array[], srcRate: number, outRate = 16000): Blob {
  // concat
  let len = 0
  for (const f of frames) len += f.length
  const merged = new Float32Array(len)
  let o = 0
  for (const f of frames) { merged.set(f, o); o += f.length }
  // downsample (linear)
  const ratio = srcRate / outRate
  const outLen = Math.floor(merged.length / ratio)
  const out = new Int16Array(outLen)
  for (let i = 0; i < outLen; i++) {
    const s = Math.max(-1, Math.min(1, merged[Math.floor(i * ratio)]))
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff
  }
  // WAV header
  const buf = new ArrayBuffer(44 + out.length * 2)
  const v = new DataView(buf)
  const ws = (off: number, s: string) => { for (let i = 0; i < s.length; i++) v.setUint8(off + i, s.charCodeAt(i)) }
  ws(0, 'RIFF'); v.setUint32(4, 36 + out.length * 2, true); ws(8, 'WAVE')
  ws(12, 'fmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true)
  v.setUint32(24, outRate, true); v.setUint32(28, outRate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true)
  ws(36, 'data'); v.setUint32(40, out.length * 2, true)
  for (let i = 0; i < out.length; i++) v.setInt16(44 + i * 2, out[i], true)
  return new Blob([buf], { type: 'audio/wav' })
}

function MicIcon() {
  return (
    <svg width="22" height="22" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
      <rect x="5.5" y="1.5" width="5" height="8" rx="2.5" /><path d="M3.5 7.5a4.5 4.5 0 0 0 9 0" /><line x1="8" y1="12" x2="8" y2="14.5" />
    </svg>
  )
}
function StopIcon() {
  return <svg width="20" height="20" viewBox="0 0 16 16" fill="currentColor"><rect x="4" y="4" width="8" height="8" rx="1.5" /></svg>
}
function PlugIcon() {
  return (
    <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
      <path d="M6 1.5v3M10 1.5v3" /><path d="M3.5 4.5h9v2.5a4.5 4.5 0 0 1-9 0V4.5Z" /><path d="M8 11.5v3" />
    </svg>
  )
}
function CheckIcon() {
  return (
    <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M3 8.5l3.5 3.5L13 4.5" />
    </svg>
  )
}
