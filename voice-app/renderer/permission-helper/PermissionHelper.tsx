import { useEffect, useState } from 'react'
import type { PermissionHelperPayload } from '../shared/types'

// Floating chip over System Settings — "drag me into the list" (HeyClicky
// pattern). The main process owns the window; this is just the UI + drag IPC.
//
// Claw speaks as CLAW. The draggable row wears the name macOS will actually
// print in the privacy list, which in a dev checkout is "Electron" — the bundle
// really is Electron.app. Previously the card took the first word of a combined
// label and introduced itself as "I'm Electron", which read as a bug.

export default function PermissionHelper() {
  const [payload, setPayload] = useState<PermissionHelperPayload | null>(null)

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
    <div className="w-full h-full flex items-center justify-center p-2 select-none">
      <div className="w-full rounded-2xl bg-[#1c1c1e]/[0.94] backdrop-blur-xl border border-white/10 shadow-2xl px-4 py-3">
        <div className="flex items-center justify-center gap-1.5 mb-2">
          <svg className="helper-arrow shrink-0" width="12" height="12" viewBox="0 0 24 24" fill="none" aria-hidden>
            <path d="M12 19V5M12 5l-6 6M12 5l6 6" stroke="rgba(255,255,255,0.55)" strokeWidth="2.2"
                  strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <p className="text-[11.5px] text-white/75 font-medium tracking-tight">
            I&apos;m Claw — drag me into the list above.
          </p>
        </div>

        <div
          draggable
          onDragStart={(e) => {
            // Electron's startDrag needs a NATIVE drag; suppress HTML5 DnD.
            e.preventDefault()
            window.electronAPI?.permissionHelper?.dragStart?.()
          }}
          className="flex items-center gap-2.5 px-2.5 py-2 rounded-xl bg-black/40 border border-white/10 cursor-grab active:cursor-grabbing hover:bg-black/55 transition-colors"
        >
          {payload.iconDataUrl
            ? <img src={payload.iconDataUrl} alt="" className="w-7 h-7 rounded-lg shrink-0 shadow-sm" />
            : <div className="w-7 h-7 rounded-lg bg-white/10 shrink-0" />}
          <div className="min-w-0 flex-1">
            <p className="text-[13px] font-semibold text-white tracking-tight truncate leading-tight">
              {payload.appName}
            </p>
            {payload.isDev && (
              // Say the quiet part out loud: in dev the row is named Electron, and
              // hiding that would send the user hunting for a "Claw" that isn't there.
              <p className="text-[10px] text-white/40 leading-tight">Claw, running from source</p>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
