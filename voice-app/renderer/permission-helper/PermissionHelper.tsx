import { useEffect, useState } from 'react'

// Floating chip over System Settings — "↑ I'm Claw — drag me into the list"
// (HeyClicky pattern). Main process owns the window; this is just the UI +
// drag-start IPC.

type HelperPayload = { kind: 'screen' | 'accessibility'; label: string }

export default function PermissionHelper() {
  const [payload, setPayload] = useState<HelperPayload | null>(null)

  useEffect(() => {
    window.electronAPI?.permissionHelper?.onShow?.((p) => setPayload(p))
    window.electronAPI?.permissionHelper?.ready?.()
    return () => {
      window.electronAPI?.removeAllListeners?.('permission-helper:show')
    }
  }, [])

  if (!payload) {
    return <div className="w-full h-full bg-transparent" />
  }

  return (
    <div className="w-full h-full flex items-center justify-center p-1.5 select-none">
      <div className="w-full rounded-2xl bg-[#1c1c1e]/[0.92] backdrop-blur-xl border border-white/10 shadow-2xl px-3.5 py-2.5">
        <p className="text-[11px] text-white/70 font-medium mb-1.5 text-center tracking-tight">
          ↑ I&apos;m {payload.label.split(' ')[0]} — drag me into the list above.
        </p>
        <div
          draggable
          onDragStart={(e) => {
            // Electron's startDrag needs a native drag; prevent default HTML DnD.
            e.preventDefault()
            window.electronAPI?.permissionHelper?.dragStart?.()
          }}
          className="flex items-center gap-2.5 px-2.5 py-2 rounded-xl bg-black/40 border border-white/10 cursor-grab active:cursor-grabbing hover:bg-black/55 transition-colors"
        >
          <div className="w-7 h-7 rounded-lg bg-[#e85d4c] flex items-center justify-center shrink-0 shadow-sm">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden>
              <path d="M4 4l7.5 16 2.2-6.3L20 11.5 4 4z" fill="white" />
            </svg>
          </div>
          <span className="text-[13px] font-semibold text-white tracking-tight truncate">
            {payload.label}
          </span>
        </div>
      </div>
    </div>
  )
}
