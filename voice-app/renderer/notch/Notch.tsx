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
  // Clicking the capsule opens a control-centre menu docked right under it.
  const [menuOpen, setMenuOpen] = useState(false)

  const islandRef = useRef<HTMLDivElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)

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
    // When the menu is open the WHOLE menu must be clickable, so report its rect,
    // not the little pill's — otherwise clicks on menu items fall through the
    // click-through canvas to the app underneath.
    const el = menuOpen ? menuRef.current : islandRef.current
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
  }, [state, offline, hover, menuOpen])

  function runMenu(id: string) {
    window.electronAPI?.notch?.menuAction(id)
    setMenuOpen(false)
  }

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

  // The docked control-centre menu — the capsule, then a glass panel hanging from
  // it with quick actions. Same "hangs from the notch" material as the ask card.
  if (menuOpen) {
    return (
      <div className="notch-root">
        <div className="notch-pill-mini" aria-hidden>
          <span className="notch-dot" />
        </div>
        <div ref={menuRef} className="notch-menu" role="menu" onClick={(e) => e.stopPropagation()}>
          <div className="notch-menu__head">
            <span className={`notch-menu__status notch--${visual}`}><span className="notch-dot" /></span>
            <span className="notch-menu__title">{offline ? 'Offline' : 'Claw'}</span>
            <button className="notch-menu__icon" onClick={() => runMenu('settings')} title="Settings" aria-label="Settings">
              <GearIcon />
            </button>
            <button className="notch-menu__icon" onClick={() => setMenuOpen(false)} title="Close" aria-label="Close">
              <XIcon />
            </button>
          </div>

          <p className="notch-menu__section">CLAW</p>
          <div className="notch-menu__grid">
            <button className="notch-menu__item" role="menuitem" onClick={() => runMenu('companion')}><MicIcon /> Companion</button>
            <button className="notch-menu__item" role="menuitem" onClick={() => runMenu('skills')}><StarIcon /> Skills</button>
            <button className="notch-menu__item" role="menuitem" onClick={() => runMenu('agents')}><BotIcon /> Agents</button>
            <button className="notch-menu__item" role="menuitem" onClick={() => runMenu('history')}><ClockIcon /> History</button>
          </div>

          <p className="notch-menu__section">APP</p>
          <button className="notch-menu__item notch-menu__item--wide" role="menuitem" onClick={() => runMenu('report-bug')}><BugIcon /> Report a bug</button>
          <button className="notch-menu__item notch-menu__item--wide notch-menu__item--danger" role="menuitem" onClick={() => runMenu('quit')}><PowerIcon /> Quit Claw</button>
        </div>
      </div>
    )
  }

  return (
    <div className="notch-root">
      <div
        ref={islandRef}
        className={`notch-island notch--${visual}${expanded ? ' is-expanded' : ''}${hover ? ' is-hover' : ''}`}
        onClick={() => setMenuOpen(true)}
        role="button"
        tabIndex={-1}
        aria-label={`Claw — ${LABELS[visual]}`}
        title="Claw menu"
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

// Minimal inline glyphs for the capsule menu (14px, currentColor).
const I = (d: string) => () => (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor"
       strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden>{d ? <path d={d} /> : null}</svg>
)
function MicIcon() { return <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg> }
const StarIcon = I("M12 2.5l2.9 6 6.6.6-5 4.3 1.5 6.5L12 16.6 5.9 20l1.5-6.5-5-4.3 6.6-.6z")
function BotIcon() { return <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden><rect x="4" y="7" width="16" height="12" rx="3"/><path d="M12 3v4M9 12h.01M15 12h.01"/></svg> }
function ClockIcon() { return <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg> }
function GearIcon() { return <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M19 5l-2 2M7 17l-2 2"/></svg> }
const XIcon = I("M6 6l12 12M18 6L6 18")
function BugIcon() { return <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden><rect x="8" y="7" width="8" height="11" rx="4"/><path d="M8 11H4M20 11h-4M8 15H4M20 15h-4M9 7l-1-2M15 7l1-2"/></svg> }
function PowerIcon() { return <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M12 3v9M6.5 7a8 8 0 1 0 11 0"/></svg> }
