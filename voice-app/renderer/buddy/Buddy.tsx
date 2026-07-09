import { useEffect, useRef, useState } from 'react'
import type { BuddyState } from '../shared/types'
import PuppyFigure from './PuppyFigure'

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
// render loop stays idle. The artwork itself lives in PuppyFigure.tsx so the
// onboarding can embed the same puppy in-page.

const BUBBLE_HIDE_MS = 6_000
const CELEBRATE_MS = 4_000
const MAX_BUBBLE_CHARS = 120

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
        <PuppyFigure state={visual} />
      </div>
    </div>
  )
}
