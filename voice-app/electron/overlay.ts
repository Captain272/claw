import { BrowserWindow, screen, app, ipcMain } from 'electron'
import path from 'path'

/* ===============================
   TUTOR OVERLAY — full-screen highlight layer (M4 UI)

   A transparent, click-through, always-on-top window covering the display
   that contains the highlight targets. Hidden by default; created lazily on
   the first 'overlay:highlight'.

   IPC:
   - 'overlay:highlight' {targets: OverlayTarget[]}  (renderer → main)
       Targets come from Claw Core's `targets` contract (core/router.py) and are
       in SCREEN coordinates. Each one is either
         * a REAL Accessibility frame (x, y, w, h)  -> the renderer draws a tight
           box around the actual control, or
         * a bare vision point (x, y)               -> the renderer draws its ring.
       Several targets may arrive at once (the guide lane returns one per step,
       carrying `step` so the renderer can number them).
       BACK-COMPAT: a single {x, y, label?} is still accepted and normalised to
       one target — the original single-point call site keeps working.

       The overlay window is placed on the display containing the FIRST target and
       the renderer receives WINDOW-LOCAL coordinates over 'overlay:show'.
       Auto-hides after 8s.
   - 'overlay:clear' (renderer → main) — hide immediately.
================================ */

const isProduction = app.isPackaged
const HIGHLIGHT_DURATION_MS = 8_000
const EXIT_ANIMATION_MS = 250 // matches overlay fade-out in styles.css

/** One highlight target — mirrors OverlayTarget in renderer/shared/types.ts.
 *  w/h are present only for Accessibility hits (a real element frame). */
export interface OverlayTarget {
  x: number
  y: number
  w?: number
  h?: number
  label?: string
  kind?: 'ax' | 'vision'
  step?: number
}

/** 'overlay:highlight' payload: `targets`, or a legacy single point. */
export interface OverlayHighlight {
  x?: number
  y?: number
  label?: string
  targets?: OverlayTarget[]
}

/** Accept both shapes, hand back a clean target list (invalid entries dropped). */
function normaliseTargets(opts: OverlayHighlight): OverlayTarget[] {
  const raw: OverlayTarget[] = Array.isArray(opts?.targets) && opts.targets.length > 0
    ? opts.targets
    : typeof opts?.x === 'number' && typeof opts?.y === 'number'
      ? [{ x: opts.x, y: opts.y, label: opts.label }]
      : []

  return raw
    .filter((t) => t && Number.isFinite(t.x) && Number.isFinite(t.y))
    .map((t) => {
      // a size is only meaningful when both dimensions are real and positive —
      // anything else degrades to a point (ring) rather than a zero-size box
      const sized = Number.isFinite(t.w as number) && Number.isFinite(t.h as number) &&
        (t.w as number) > 0 && (t.h as number) > 0
      return {
        x: Math.round(t.x),
        y: Math.round(t.y),
        ...(sized ? { w: Math.round(t.w as number), h: Math.round(t.h as number) } : {}),
        ...(t.label ? { label: t.label } : {}),
        ...(t.kind ? { kind: t.kind } : {}),
        ...(Number.isFinite(t.step as number) ? { step: t.step } : {})
      }
    })
}

let overlayWindow: BrowserWindow | null = null
let hideTimer: ReturnType<typeof setTimeout> | null = null

// Same readiness gate pattern as windowManager's HUD: never send 'overlay:show'
// before the renderer mounted its listeners (the window is created lazily, so
// the very first highlight always races the load otherwise).
let overlayReadyResolve: (() => void) | null = null
let overlayReadyPromise: Promise<void> = new Promise<void>((resolve) => {
  overlayReadyResolve = resolve
})

function markOverlayReady(): void {
  if (overlayReadyResolve) {
    overlayReadyResolve()
    overlayReadyResolve = null
  }
}

function resetOverlayReady(): void {
  if (overlayReadyResolve) return
  overlayReadyPromise = new Promise<void>((resolve) => {
    overlayReadyResolve = resolve
  })
}

function createOverlayWindow(bounds: Electron.Rectangle): BrowserWindow {
  overlayWindow = new BrowserWindow({
    x: bounds.x,
    y: bounds.y,
    width: bounds.width,
    height: bounds.height,

    frame: false,
    transparent: true,
    resizable: false,
    hasShadow: false,
    skipTaskbar: true,
    focusable: false,
    show: false,
    type: 'panel',
    alwaysOnTop: true,
    enableLargerThanScreen: true,

    webPreferences: {
      preload: path.join(__dirname, '../preload/preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      devTools: !isProduction,
    }
  })

  overlayWindow.setAlwaysOnTop(true, 'screen-saver')
  overlayWindow.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true })
  overlayWindow.setFullScreenable(false)
  overlayWindow.setIgnoreMouseEvents(true, { forward: true })
  try {
    overlayWindow.setHiddenInMissionControl(true)
  } catch { /* not available on this platform/version */ }

  if (process.env.ELECTRON_RENDERER_URL) {
    overlayWindow.loadURL(`${process.env.ELECTRON_RENDERER_URL}#/overlay`)
  } else {
    overlayWindow.loadFile(path.join(__dirname, '../renderer/index.html'), {
      hash: '/overlay'
    })
  }

  overlayWindow.on('closed', () => {
    overlayWindow = null
    cancelHideTimer()
  })

  overlayWindow.webContents.on('did-start-loading', resetOverlayReady)

  return overlayWindow
}

function cancelHideTimer(): void {
  if (hideTimer) {
    clearTimeout(hideTimer)
    hideTimer = null
  }
}

async function showHighlight(targets: OverlayTarget[]): Promise<void> {
  // Cover the display that contains the FIRST target (the primary/step-1 one).
  const display = screen.getDisplayNearestPoint({ x: targets[0].x, y: targets[0].y })
  const { bounds } = display

  if (!overlayWindow || overlayWindow.isDestroyed()) {
    createOverlayWindow(bounds)
  } else {
    overlayWindow.setBounds(bounds)
  }

  cancelHideTimer()
  await overlayReadyPromise
  if (!overlayWindow || overlayWindow.isDestroyed()) return
  cancelHideTimer() // a clear could have raced during the await

  // Convert screen coords → window-local coords for the renderer. Targets on
  // another display would land outside this window, so drop them rather than
  // draw them clamped to an edge (a box in the wrong place is worse than none).
  const local = targets
    .map((t) => ({ ...t, x: t.x - bounds.x, y: t.y - bounds.y }))
    .filter((t) => t.x >= 0 && t.y >= 0 && t.x <= bounds.width && t.y <= bounds.height)
  if (local.length === 0) return

  overlayWindow.webContents.send('overlay:show', { targets: local })
  overlayWindow.showInactive()
  overlayWindow.setAlwaysOnTop(true, 'screen-saver')
  overlayWindow.moveTop()

  hideTimer = setTimeout(() => hideOverlay(false), HIGHLIGHT_DURATION_MS)
}

function hideOverlay(immediate: boolean): void {
  cancelHideTimer()
  if (!overlayWindow || overlayWindow.isDestroyed()) return
  overlayWindow.webContents.send('overlay:hide')
  if (immediate) {
    overlayWindow.hide()
  } else {
    // Let the renderer play its fade-out before the window vanishes.
    hideTimer = setTimeout(() => {
      hideTimer = null
      if (overlayWindow && !overlayWindow.isDestroyed()) overlayWindow.hide()
    }, EXIT_ANIMATION_MS)
  }
}

/** Called once from main.ts on app ready — registers IPC. The window itself
 *  is created lazily on the first highlight. */
export function initOverlay(): void {
  ipcMain.on('overlay:ready', () => markOverlayReady())

  ipcMain.on('overlay:highlight', (_event, opts: OverlayHighlight) => {
    const targets = normaliseTargets(opts || {})
    if (targets.length === 0) return
    const boxes = targets.filter((t) => t.w && t.h).length
    console.log(`[overlay] highlight ${targets.length} target(s) `
      + `(${boxes} box, ${targets.length - boxes} ring):`,
      targets.map((t) => `${t.label || '?'}@${t.x},${t.y}`).join(' | '))
    showHighlight(targets).catch((err) => {
      console.warn('[overlay] highlight failed:', err instanceof Error ? err.message : err)
    })
  })

  ipcMain.on('overlay:clear', () => hideOverlay(true))
}

/** before-quit cleanup — clear pending timers. */
export function destroyOverlay(): void {
  cancelHideTimer()
}
