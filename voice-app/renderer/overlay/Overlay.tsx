import { useEffect, useState } from 'react'
import type { OverlayTarget } from '../shared/types'

// Tutor overlay renderer (window: electron/overlay.ts, #/overlay).
//
// Full-screen transparent, click-through layer. Main sends 'overlay:show' with
// WINDOW-LOCAL targets (converted from the SCREEN coords in the core's `targets`
// contract — see core/router.py). Two shapes, decided by the data:
//
//   * w/h present  -> the core resolved a REAL element frame from the macOS
//                     Accessibility API, so we draw a tight BOX around the actual
//                     control (rounded rect, accent stroke, soft glow).
//   * no w/h       -> a vision-model point, no size known: fall back to the
//                     original pulsing RING at that point.
//
// Several targets can be shown at once (the guide lane returns one per step) —
// those carry `step`, and a multi-target sequence renders numbered badges so the
// order is readable at a glance.
//
// 'overlay:hide' fades everything out; the main process hides the window after
// the fade (and after 8s automatically). Everything is pointer-events-none and
// CSS-driven; motion is dropped under prefers-reduced-motion (styles.css).

interface Shown {
  targets: OverlayTarget[]
  key: number // remount on every show so the entrance animation replays
}

export default function Overlay() {
  const [shown, setShown] = useState<Shown | null>(null)
  const [exiting, setExiting] = useState(false)

  useEffect(() => {
    document.body.classList.add('overlay-body')

    window.electronAPI?.overlay?.onShow(({ targets }) => {
      if (!targets || targets.length === 0) return
      setExiting(false)
      setShown({ targets, key: Date.now() })
    })
    window.electronAPI?.overlay?.onHide(() => {
      setExiting(true)
    })

    // Tell main we're mounted — it gates the first 'overlay:show' on this.
    window.electronAPI?.overlay?.ready()

    return () => {
      document.body.classList.remove('overlay-body')
      window.electronAPI?.removeAllListeners?.('overlay:show')
      window.electronAPI?.removeAllListeners?.('overlay:hide')
    }
  }, [])

  if (!shown) return null

  // Number the targets only when there's a sequence to follow — a lone target
  // needs no "1" badge.
  const numbered = shown.targets.length > 1

  return (
    <div key={shown.key} className={`overlay-root ${exiting ? 'overlay-root--exit' : ''}`}>
      {shown.targets.map((t, i) => (
        <Target
          key={`${t.x},${t.y},${i}`}
          target={t}
          index={i}
          badge={numbered ? (t.step ?? i + 1) : null}
        />
      ))}
    </div>
  )
}

/** One highlight: a tight box when the frame is real, else the pulsing ring.
 *  `index` staggers the entrance so a multi-step sequence lands in order. */
function Target({ target, index, badge }: {
  target: OverlayTarget
  index: number
  badge: number | null
}) {
  const { x, y, w, h, label } = target
  // stagger, capped — six steps shouldn't take a second to all appear
  const delay = { animationDelay: `${Math.min(index, 5) * 70}ms` }

  if (w && h) {
    // Real AX frame: box the actual control. x/y is the element CENTER (the core
    // sends the click point), so back out the top-left corner for the rect.
    return (
      <div
        className="overlay-box"
        style={{ left: x - w / 2, top: y - h / 2, width: w, height: h, ...delay }}
      >
        <span className="overlay-box__glow" />
        {badge !== null && <span className="overlay-box__badge">{badge}</span>}
        {label && <div className="overlay-caption overlay-caption--box">{label}</div>}
      </div>
    )
  }

  // Vision point: no size known — the original ring.
  return (
    <div className="overlay-target" style={{ left: x, top: y, ...delay }}>
      <span className="overlay-ring" />
      <span className="overlay-ring overlay-ring--echo" />
      <span className="overlay-dot" />
      {badge !== null && <span className="overlay-target__badge">{badge}</span>}
      {label && <div className="overlay-caption">{label}</div>}
    </div>
  )
}
