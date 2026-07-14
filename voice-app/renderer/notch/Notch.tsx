import { useEffect, useRef, useState } from 'react'
import type { NotchPrompt, NotchState } from '../shared/types'

// Notch island renderer (window: electron/notch.ts, own HTML entry at /notch).
//
// Ambient status that hangs out of the notch. Collapsed it's a minimal pill; it
// expands into a wider island whenever Claw is doing something:
//
//   idle       collapsed pill, a single slow-breathing dot
//   listening  expanded, subtle pulse + a ring that breathes around the dot
//   thinking   expanded, gradient sweep across the island + three bouncing dots
//   speaking   expanded, animated waveform bars
//   error      "Offline" — also forced while Claw Core is unreachable
//
// The window is a wide transparent canvas and is click-through by default. We
// report the island's own rect ('notch:rect') whenever it resizes; the main process
// hit-tests the real cursor against it (electron/notch.ts) and drops the ignore
// only while the cursor is on the art, so everything around the island still passes
// clicks through. Main pushes the result back as 'notch:hover' (a non-focusable
// panel never receives forwarded DOM mouse-moves, so the renderer cannot see the
// cursor itself). Clicking opens the main window.
//
// All motion is CSS (styles.css "NOTCH ISLAND" section) and is dropped under
// prefers-reduced-motion.

const LABELS: Record<NotchState, string> = {
  idle: 'Claw',
  listening: 'Listening',
  thinking: 'Thinking',
  speaking: 'Speaking',
  celebrating: 'Done',
  error: 'Offline'
}

/** Bar heights (%) for the speaking waveform — fixed set, animated in CSS. */
const BARS = [42, 78, 55, 100, 62, 88, 48]

export default function Notch() {
  const [state, setState] = useState<NotchState>('idle')
  const [offline, setOffline] = useState(false)
  const [hover, setHover] = useState(false)
  // A question Claw is asking right here in the capsule (integration pitch,
  // confirmation, alert) — see NotchPrompt. null when there's nothing to answer.
  const [prompt, setPrompt] = useState<NotchPrompt | null>(null)

  const islandRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    document.body.classList.add('notch-body')

    window.electronAPI?.notch?.onState(({ state: next }) => setState(next))
    window.electronAPI?.notch?.onHover((hovering) => setHover(hovering))
    window.electronAPI?.notch?.onAsk((next) => setPrompt((next as NotchPrompt) ?? null))
    // Brain liveness is broadcast to ALL windows — no relay needed here.
    window.electronAPI?.onClawHealth?.((healthy) => setOffline(!healthy))

    // Tell main we're mounted so it can replay the state we missed while loading.
    window.electronAPI?.notch?.ready()

    return () => {
      document.body.classList.remove('notch-body')
      window.electronAPI?.removeAllListeners?.('notch:state')
      window.electronAPI?.removeAllListeners?.('notch:hover')
      window.electronAPI?.removeAllListeners?.('notch:ask')
      window.electronAPI?.removeAllListeners?.('claw:health')
    }
  }, [])

  function answer(action: string) {
    if (!prompt) return
    window.electronAPI?.notch?.answer(prompt.id, action)
    setPrompt(null)     // optimistic — main clears it too
  }

  // Publish the island's rect so main can hit-test the cursor against it. The
  // island animates its width for ~340ms, so re-measure until it settles — a stale
  // rect would leave a dead strip of the pill click-through (or worse, keep the
  // canvas swallowing clicks next to it).
  useEffect(() => {
    const el = islandRef.current
    if (!el) return
    let raf = 0
    const deadline = performance.now() + 500
    const publish = () => {
      const r = el.getBoundingClientRect()
      window.electronAPI?.notch?.setRect({ x: r.left, y: r.top, w: r.width, h: r.height })
      if (performance.now() < deadline) raf = requestAnimationFrame(publish)
    }
    publish()
    return () => cancelAnimationFrame(raf)
  }, [state, offline, hover])

  // Offline overrides whatever the pipelines say — same rule the buddy uses.
  const visual: NotchState = offline ? 'error' : state
  const expanded = visual !== 'idle' || hover

  // A pending question takes over the island. It is the whole point of the
  // surface at that moment, and it must not be dismissable by a stray click —
  // so the card swallows the click that would otherwise open the main window.
  if (prompt) {
    return (
      <div className="notch-root">
        <div
          ref={islandRef}
          className="notch-card"
          onClick={(e) => e.stopPropagation()}
          role="dialog"
          aria-label={prompt.title}
        >
          <p className="notch-card__title">{prompt.title}</p>
          {prompt.body && <p className="notch-card__body">{prompt.body}</p>}

          {prompt.chips && prompt.chips.length > 0 && (
            <div className="notch-card__chips">
              {prompt.chips.map((c) => (
                <span key={c} className="notch-card__chip">{c}</span>
              ))}
            </div>
          )}

          <div className="notch-card__actions">
            {prompt.actions.map((a) => (
              <button
                key={a.id}
                onClick={() => answer(a.id)}
                className={`notch-card__btn notch-card__btn--${a.kind || 'secondary'}`}
              >
                {a.label}
              </button>
            ))}
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="notch-root">
      <div
        ref={islandRef}
        className={`notch-island notch--${visual}${expanded ? ' is-expanded' : ''}${hover ? ' is-hover' : ''}`}
        onClick={() => window.electronAPI?.notch?.click()}
        role="button"
        tabIndex={-1}
        aria-label={`Claw — ${LABELS[visual]}`}
        title="Open Claw"
      >
        {/* thinking: a gradient sweeps across the island */}
        {visual === 'thinking' && <span className="notch-sweep" aria-hidden />}

        <span className="notch-indicator" aria-hidden>
          <span className="notch-dot" />
          {visual === 'listening' && <span className="notch-ring" />}
        </span>

        {expanded && (
          <span className="notch-label">{LABELS[visual]}</span>
        )}

        {visual === 'speaking' && (
          <span className="notch-wave" aria-hidden>
            {BARS.map((h, i) => (
              <span
                key={i}
                className="notch-bar"
                style={{ ['--bar-h' as string]: `${h}%`, animationDelay: `${i * 90}ms` }}
              />
            ))}
          </span>
        )}

        {visual === 'thinking' && (
          <span className="notch-dots" aria-hidden>
            <span /><span /><span />
          </span>
        )}
      </div>
    </div>
  )
}
