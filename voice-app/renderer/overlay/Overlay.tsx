import { useEffect, useState } from 'react'

// Tutor overlay renderer (window: electron/overlay.ts, #/overlay).
//
// Full-screen transparent, click-through layer. Main sends 'overlay:show'
// with WINDOW-LOCAL coordinates (already converted from the screen point in
// /listen's "point" field) — we draw a pulsing highlight ring there plus an
// optional caption. 'overlay:hide' fades everything out; the main process
// hides the window after the fade (and after 8s automatically).

interface Highlight {
  x: number
  y: number
  label?: string
  key: number // remount on every show so the entrance animation replays
}

export default function Overlay() {
  const [highlight, setHighlight] = useState<Highlight | null>(null)
  const [exiting, setExiting] = useState(false)

  useEffect(() => {
    document.body.classList.add('overlay-body')

    window.electronAPI?.overlay?.onShow(({ x, y, label }) => {
      setExiting(false)
      setHighlight({ x, y, label, key: Date.now() })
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

  if (!highlight) return null

  return (
    <div key={highlight.key} className={`overlay-root ${exiting ? 'overlay-root--exit' : ''}`}>
      <div className="overlay-target" style={{ left: highlight.x, top: highlight.y }}>
        <span className="overlay-ring" />
        <span className="overlay-ring overlay-ring--echo" />
        <span className="overlay-dot" />
        {highlight.label && <div className="overlay-caption">{highlight.label}</div>}
      </div>
    </div>
  )
}
