import { useEffect, useRef, useState } from 'react'
import type { BuddyState } from '../shared/types'

// Buddy — the cursor companion character (window: electron/buddy.ts, #/buddy).
//
// A tiny round cream blob with expressive eyes, driven by 'buddy:state' IPC:
//   idle        slow bob + occasional blink
//   listening   leans forward, eyes wide, pulsing mic ring
//   thinking    eyes look up, animated "…" dots
//   speaking    mouth talks (scaleY oscillation), slight bounce
//   celebrating happy arc eyes + CSS confetti burst (auto-reverts to idle)
//   error       grey tint, sleepy eyes (also forced while Claw Core is offline)
//
// The window itself is click-through; everything here is pointer-events-none.
// The main process eases the window toward the cursor; all character motion
// is pure CSS (styles.css "BUDDY" section) so the render loop stays idle.

const BUBBLE_HIDE_MS = 6_000
const CELEBRATE_MS = 4_000
const MAX_BUBBLE_CHARS = 120

const CONFETTI = [
  { dx: -34, dy: -46, rot: 200, delay: 0, color: '#E03030' },
  { dx: 30, dy: -52, rot: -160, delay: 0.05, color: '#C28A14' },
  { dx: -48, dy: -20, rot: 140, delay: 0.1, color: '#00C896' },
  { dx: 46, dy: -26, rot: -220, delay: 0.02, color: '#38B6FF' },
  { dx: -18, dy: -58, rot: 260, delay: 0.12, color: '#FF8C42' },
  { dx: 14, dy: -60, rot: -120, delay: 0.08, color: '#E03030' },
  { dx: -40, dy: -36, rot: 180, delay: 0.15, color: '#38B6FF' },
  { dx: 40, dy: -42, rot: -200, delay: 0.18, color: '#C28A14' },
]

export default function Buddy() {
  const [state, setState] = useState<BuddyState>('idle')
  const [bubble, setBubble] = useState<string | null>(null)
  const [offline, setOffline] = useState(false)

  const bubbleTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const celebrateTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => {
    document.body.classList.add('buddy-body')

    window.electronAPI?.buddy?.onState(({ state: next, text }) => {
      setState(next)

      // Celebrating is a one-shot burst — bounce back to idle by itself.
      if (celebrateTimer.current) {
        clearTimeout(celebrateTimer.current)
        celebrateTimer.current = null
      }
      if (next === 'celebrating') {
        celebrateTimer.current = setTimeout(() => setState('idle'), CELEBRATE_MS)
      }

      if (text && text.trim()) {
        const t = text.trim()
        setBubble(t.length > MAX_BUBBLE_CHARS ? `${t.slice(0, MAX_BUBBLE_CHARS - 1)}…` : t)
        if (bubbleTimer.current) clearTimeout(bubbleTimer.current)
        bubbleTimer.current = setTimeout(() => setBubble(null), BUBBLE_HIDE_MS)
      }
    })

    // Brain liveness is broadcast to ALL windows — no relay needed here.
    window.electronAPI?.onClawHealth?.((healthy) => setOffline(!healthy))

    return () => {
      document.body.classList.remove('buddy-body')
      window.electronAPI?.removeAllListeners?.('buddy:state')
      window.electronAPI?.removeAllListeners?.('claw:health')
      if (bubbleTimer.current) clearTimeout(bubbleTimer.current)
      if (celebrateTimer.current) clearTimeout(celebrateTimer.current)
    }
  }, [])

  // Offline overrides whatever the pipelines say — the buddy naps.
  const visual: BuddyState = offline ? 'error' : state

  return (
    <div className="buddy-root">
      {/* speech bubble — above the character, auto-hides */}
      {bubble && (
        <div className="buddy-bubble">
          {bubble}
          <span className="buddy-bubble-tail" />
        </div>
      )}

      <div className={`buddy-char buddy--${visual}`}>
        {/* confetti burst (celebrating only) */}
        {visual === 'celebrating' && (
          <div className="buddy-confetti">
            {CONFETTI.map((p, i) => (
              <span
                key={i}
                className="buddy-confetti-piece"
                style={{
                  '--dx': `${p.dx}px`,
                  '--dy': `${p.dy}px`,
                  '--rot': `${p.rot}deg`,
                  background: p.color,
                  animationDelay: `${p.delay}s`,
                } as React.CSSProperties}
              />
            ))}
          </div>
        )}

        {/* pulsing mic ring (listening only) */}
        <span className="buddy-ring" />

        {/* thinking dots */}
        <div className="buddy-dots">
          <span /><span /><span />
        </div>

        {/* the character itself */}
        <svg className="buddy-svg" width="84" height="84" viewBox="0 0 96 96" fill="none">
          {/* body — soft cream blob with an ink outline */}
          <path
            className="buddy-blob"
            d="M48 18c19 0 32 13.5 32 32.5S67.5 82 48 82 16 69.5 16 50.5 29 18 48 18Z"
            fill="#F0EDE4"
            stroke="#1A1714"
            strokeWidth="2.5"
          />
          {/* cheeks — warm accent blush */}
          <g className="buddy-cheeks" fill="#E03030" opacity="0.22">
            <circle cx="30" cy="58" r="5" />
            <circle cx="66" cy="58" r="5" />
          </g>
          {/* eyes */}
          <g className="buddy-eyes">
            <g className="buddy-eyes-open" fill="#1A1714">
              <circle className="buddy-eye" cx="37" cy="49" r="4.5" />
              <circle className="buddy-eye" cx="59" cy="49" r="4.5" />
            </g>
            <g className="buddy-eyes-happy" stroke="#1A1714" strokeWidth="3" strokeLinecap="round" fill="none">
              <path d="M32 50c2.5-4.5 7.5-4.5 10 0" />
              <path d="M54 50c2.5-4.5 7.5-4.5 10 0" />
            </g>
            <g className="buddy-eyes-sleepy" stroke="#1A1714" strokeWidth="3" strokeLinecap="round">
              <line x1="32" y1="50" x2="42" y2="50" />
              <line x1="54" y1="50" x2="64" y2="50" />
            </g>
          </g>
          {/* mouth */}
          <rect className="buddy-mouth" x="43" y="61" width="10" height="7" rx="3.5" fill="#1A1714" />
        </svg>
      </div>
    </div>
  )
}
