import { useEffect, useRef, useState } from 'react'
import type { BuddyState } from '../shared/types'

// Buddy — the cursor companion character (window: electron/buddy.ts, #/buddy).
//
// Claw is a little cream puppy — floppy ears, button nose, waggy tail —
// driven by 'buddy:state' IPC:
//   idle        gentle breathing bob, occasional blink + ear twitch, lazy tail sway
//   listening   ears perk up, curious head tilt, eyes wide, pulsing ring
//   thinking    eyes look up, one ear half-raised, "…" dots, slow tail tick
//   speaking    mouth talks (pink tongue peeks), happy eyes, medium tail wag
//   celebrating fast tail wag, tongue out, squinty-happy eyes, hop + confetti
//   error       lies down for a nap — ears droop, eyes closed, grey tint, "zzz"
//               (also forced while Claw Core is offline)
//
// The window itself is click-through; everything here is pointer-events-none.
// The main process eases the window toward the cursor; all character motion
// is pure CSS (styles.css "BUDDY" section — transform/opacity only) so the
// render loop stays idle.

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

// Puppy coat — harmonised with the app's cream/ink design tokens (styles.css):
// body = --color-cream, ears/tail a warmer tan step below it, snout a touch
// lighter than the coat, ink outline = --color-ink, blush = --color-accent.
const COAT = '#F0EDE4'      // --color-cream
const COAT_LIGHT = '#FAF8F1' // snout / paws highlight
const EAR = '#DFCFAF'        // warm tan (between cream-dark and gold)
const INK = '#1A1714'        // --color-ink
const TONGUE = '#EF8A9C'     // soft pink, sits happily next to --color-accent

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

  // Offline overrides whatever the pipelines say — the puppy naps.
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

        {/* nap zzz (error/offline only) */}
        <div className="buddy-zzz" aria-hidden>
          <span>z</span><span>z</span><span>z</span>
        </div>

        {/* the puppy */}
        <svg className="buddy-svg" width="60" height="60" viewBox="0 0 96 96" fill="none">
          {/* tail — chunky wag, drawn as an outlined stroke so it never reads
              as a skinny mouse tail; base hides behind the body */}
          <g className="buddy-tail">
            <path d="M61 76 Q 71 73 75.5 63.5" stroke={INK} strokeWidth="11.5" strokeLinecap="round" fill="none" />
            <path d="M61 76 Q 71 73 75.5 63.5" stroke={EAR} strokeWidth="7" strokeLinecap="round" fill="none" />
          </g>

          {/* body — small, hinted below the head */}
          <ellipse className="buddy-body" cx="48" cy="78.5" rx="17" ry="10.5"
            fill={COAT} stroke={INK} strokeWidth="2.5" />

          {/* front paws */}
          <g className="buddy-paws" stroke={INK} strokeWidth="2" fill={COAT_LIGHT}>
            <ellipse cx="40.5" cy="87" rx="5" ry="3.4" />
            <ellipse cx="55.5" cy="87" rx="5" ry="3.4" />
          </g>

          {/* head group — ears attach behind the head so the tilt carries them */}
          <g className="buddy-head">
            {/* long floppy drop ears — hang DOWN past the cheeks (the doggiest
                silhouette there is; upright/round side ears read as rodent) */}
            <path
              className="buddy-ear buddy-ear--l"
              d="M31 25 C 20 24 13.5 33 15.5 45 C 17 54.5 23 60.5 28.5 57.5 C 33 55 33.5 42 32.5 31 Z"
              fill={EAR} stroke={INK} strokeWidth="2.5" strokeLinejoin="round"
            />
            <path
              className="buddy-ear buddy-ear--r"
              d="M65 25 C 76 24 82.5 33 80.5 45 C 79 54.5 73 60.5 67.5 57.5 C 63 55 62.5 42 63.5 31 Z"
              fill={EAR} stroke={INK} strokeWidth="2.5" strokeLinejoin="round"
            />

            {/* head */}
            <ellipse cx="48" cy="46" rx="24.5" ry="22"
              fill={COAT} stroke={INK} strokeWidth="2.5" />

            {/* beagle-style patch over one eye */}
            <circle cx="60.5" cy="42" r="9" fill={EAR} opacity="0.55" />

            {/* cowlick tuft */}
            <path d="M46 24.5 C 45.5 20 51 19.5 50.5 23.8"
              stroke={INK} strokeWidth="2" strokeLinecap="round" fill="none" />

            {/* snout patch */}
            <ellipse cx="48" cy="55" rx="11" ry="8" fill={COAT_LIGHT} />

            {/* cheeks — warm accent blush */}
            <g className="buddy-cheeks" fill="#E03030" opacity="0.18">
              <circle cx="31.5" cy="51.5" r="4" />
              <circle cx="64.5" cy="51.5" r="4" />
            </g>

            {/* eyes — big, set low on the face; one variant visible per state */}
            <g className="buddy-eyes">
              <g className="buddy-eyes-open">
                <circle cx="37.5" cy="44.5" r="4.4" fill={INK} />
                <circle cx="59.5" cy="44.5" r="4.4" fill={INK} />
                <circle cx="35.9" cy="43" r="1.5" fill="#FFFFFF" opacity="0.9" />
                <circle cx="57.9" cy="43" r="1.5" fill="#FFFFFF" opacity="0.9" />
                <circle cx="38.9" cy="46.2" r="0.75" fill="#FFFFFF" opacity="0.6" />
                <circle cx="60.9" cy="46.2" r="0.75" fill="#FFFFFF" opacity="0.6" />
              </g>
              <g className="buddy-eyes-happy" stroke={INK} strokeWidth="2.8" strokeLinecap="round" fill="none">
                <path d="M33 46c2.4-4.2 6.8-4.2 9.2 0" />
                <path d="M55 46c2.4-4.2 6.8-4.2 9.2 0" />
              </g>
              <g className="buddy-eyes-sleepy" stroke={INK} strokeWidth="2.8" strokeLinecap="round" fill="none">
                <path d="M33.5 44.5c2.3 3 6.4 3 8.7 0" />
                <path d="M55.5 44.5c2.3 3 6.4 3 8.7 0" />
              </g>
            </g>

            {/* button nose (+ shine) — small and close to the mouth */}
            <ellipse cx="48" cy="51.5" rx="3.4" ry="2.6" fill={INK} />
            <circle cx="46.9" cy="50.6" r="0.9" fill="#FFFFFF" opacity="0.65" />

            {/* mouth — closed "w" by default; open mouth + tongue for talking */}
            <path
              className="buddy-mouth-closed"
              d="M43.8 55.5 Q46 58 48 56 Q50 58 52.2 55.5"
              stroke={INK} strokeWidth="2.2" strokeLinecap="round" fill="none"
            />
            <g className="buddy-mouth-open-g">
              <ellipse className="buddy-mouth-open" cx="48" cy="59" rx="3.9" ry="3" fill={INK} />
              <rect className="buddy-tongue" x="45.9" y="57.6" width="4.2" height="6" rx="2.1" fill={TONGUE} />
            </g>
          </g>
        </svg>
      </div>
    </div>
  )
}
