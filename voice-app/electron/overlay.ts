import { BrowserWindow, screen, app, ipcMain } from 'electron'
import path from 'path'

/* ===============================
   TUTOR OVERLAY — full-screen highlight layer (M4 UI)

   A transparent, click-through, always-on-top window covering the display
   that contains the highlight target. Hidden by default; created lazily on
   the first 'overlay:highlight'.

   IPC:
   - 'overlay:highlight' {x, y, label?}  (renderer → main)
       x/y are SCREEN coordinates from Claw Core's /listen "point" field.
       The overlay window is placed on the display containing the point and
       the renderer receives WINDOW-LOCAL coordinates over 'overlay:show'.
       Auto-hides after 8s.
   - 'overlay:clear' (renderer → main) — hide immediately.
================================ */

const isProduction = app.isPackaged
const HIGHLIGHT_DURATION_MS = 8_000
const EXIT_ANIMATION_MS = 250 // matches overlay fade-out in styles.css

export interface OverlayHighlight {
  x: number
  y: number
  label?: string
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

async function showHighlight({ x, y, label }: OverlayHighlight): Promise<void> {
  // Cover the display that contains the target point.
  const display = screen.getDisplayNearestPoint({ x, y })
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

  // Convert screen coords → window-local coords for the renderer.
  overlayWindow.webContents.send('overlay:show', {
    x: x - bounds.x,
    y: y - bounds.y,
    label
  })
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
    if (!opts || typeof opts.x !== 'number' || typeof opts.y !== 'number') return
    console.log('[overlay] highlight at', opts.x, opts.y, opts.label ? `"${opts.label}"` : '')
    showHighlight(opts).catch((err) => {
      console.warn('[overlay] highlight failed:', err instanceof Error ? err.message : err)
    })
  })

  ipcMain.on('overlay:clear', () => hideOverlay(true))
}

/** before-quit cleanup — clear pending timers. */
export function destroyOverlay(): void {
  cancelHideTimer()
}
