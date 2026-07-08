import { BrowserWindow, screen, app, ipcMain } from 'electron'
import { readFileSync, writeFileSync } from 'fs'
import path from 'path'

/* ===============================
   BUDDY WINDOW — cursor companion

   A small transparent, frameless, click-through window that trails the
   cursor (offset +24,+24) and hosts the animated Claw character
   (renderer/buddy/Buddy.tsx, routed at #/buddy).

   - always-on-top at 'screen-saver' level, visible on all workspaces,
     hidden from the dock/mission control, never focusable.
   - Follow loop: polls screen.getCursorScreenPoint() at ~30fps while the
     buddy is visible, eases the window toward the target (exponential
     smoothing — Electron window moves are stepwise, so the easing lives
     here in the main process; the character adds its own CSS motion on
     top). The loop is fully paused while the buddy is hidden.
   - NOT excluded from screen capture (no setContentProtection): Claw
     screenshots the screen for vision, and hiding the buddy from capture
     would also hide it from the user's own recordings inconsistently
     across macOS versions. Instead the buddy sits offset from the cursor
     so it rarely photobombs the point of interest.
================================ */

const isProduction = app.isPackaged

const BUDDY_WIDTH = 260   // wide enough for the speech bubble
const BUDDY_HEIGHT = 190  // bubble above + character below
const FOLLOW_INTERVAL_MS = 33 // ~30fps
const CURSOR_OFFSET_X = 24
const CURSOR_OFFSET_Y = 24
const EASE = 0.35 // exponential smoothing factor per tick

export type BuddyState = 'idle' | 'listening' | 'thinking' | 'speaking' | 'celebrating' | 'error'

let buddyWindow: BrowserWindow | null = null
let followInterval: ReturnType<typeof setInterval> | null = null
let buddyEnabled: boolean | null = null // lazy-loaded from settings
let posX = 0
let posY = 0
let enabledChangeListeners: Array<() => void> = []

// ─── Settings persistence (same settings.json main.ts uses) ───

function getSettingsPath(): string {
  return path.join(app.getPath('userData'), 'settings.json')
}

function loadSettings(): Record<string, unknown> {
  try {
    return JSON.parse(readFileSync(getSettingsPath(), 'utf-8'))
  } catch {
    return {}
  }
}

function saveSetting(key: string, value: unknown): void {
  const settings = loadSettings()
  settings[key] = value
  try {
    writeFileSync(getSettingsPath(), JSON.stringify(settings, null, 2))
  } catch (err) {
    console.warn('[buddy] Failed to persist setting:', err instanceof Error ? err.message : err)
  }
}

export function isBuddyEnabled(): boolean {
  if (buddyEnabled === null) {
    buddyEnabled = loadSettings().buddyEnabled !== false // default: on
  }
  return buddyEnabled
}

/** Tray (and anyone else) can subscribe to rebuild its checkbox on toggle. */
export function onBuddyEnabledChanged(cb: () => void): void {
  enabledChangeListeners.push(cb)
}

// ─── Window ───

function createBuddyWindow(): BrowserWindow {
  buddyWindow = new BrowserWindow({
    width: BUDDY_WIDTH,
    height: BUDDY_HEIGHT,

    frame: false,
    transparent: true,
    resizable: false,
    hasShadow: false,
    skipTaskbar: true,
    focusable: false,
    show: false,
    type: 'panel',
    alwaysOnTop: true,

    webPreferences: {
      preload: path.join(__dirname, '../preload/preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      devTools: !isProduction,
    }
  })

  // Float above everything, on every space, invisible to mission control.
  buddyWindow.setAlwaysOnTop(true, 'screen-saver')
  buddyWindow.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true })
  buddyWindow.setFullScreenable(false)
  // Click-through: mouse events pass to whatever is underneath.
  buddyWindow.setIgnoreMouseEvents(true, { forward: true })
  try {
    buddyWindow.setHiddenInMissionControl(true)
  } catch { /* not available on this platform/version */ }

  if (process.env.ELECTRON_RENDERER_URL) {
    buddyWindow.loadURL(`${process.env.ELECTRON_RENDERER_URL}#/buddy`)
  } else {
    buddyWindow.loadFile(path.join(__dirname, '../renderer/index.html'), {
      hash: '/buddy'
    })
  }

  buddyWindow.on('closed', () => {
    buddyWindow = null
    stopFollowLoop()
  })

  return buddyWindow
}

export function getBuddyWindow(): BrowserWindow | null {
  return buddyWindow
}

// ─── Cursor-follow loop ───

/** Cursor + offset, clamped so the window stays fully on its display. */
function getTargetPosition(): { x: number; y: number } {
  const cursor = screen.getCursorScreenPoint()
  const display = screen.getDisplayNearestPoint(cursor)
  const { workArea } = display

  let x = cursor.x + CURSOR_OFFSET_X
  let y = cursor.y + CURSOR_OFFSET_Y
  x = Math.min(Math.max(x, workArea.x), workArea.x + workArea.width - BUDDY_WIDTH)
  y = Math.min(Math.max(y, workArea.y), workArea.y + workArea.height - BUDDY_HEIGHT)
  return { x, y }
}

function startFollowLoop(): void {
  if (followInterval) return
  // Snap to the target once so the buddy doesn't glide across the screen on show.
  const target = getTargetPosition()
  posX = target.x
  posY = target.y
  buddyWindow?.setPosition(Math.round(posX), Math.round(posY), false)

  followInterval = setInterval(() => {
    if (!buddyWindow || buddyWindow.isDestroyed() || !buddyWindow.isVisible()) return
    const t = getTargetPosition()
    posX += (t.x - posX) * EASE
    posY += (t.y - posY) * EASE
    const rx = Math.round(posX)
    const ry = Math.round(posY)
    const [cx, cy] = buddyWindow.getPosition()
    if (rx !== cx || ry !== cy) {
      buddyWindow.setPosition(rx, ry, false)
    }
  }, FOLLOW_INTERVAL_MS)
}

function stopFollowLoop(): void {
  if (followInterval) {
    clearInterval(followInterval)
    followInterval = null
  }
}

// ─── State broadcast ───

/** Push a state (+ optional bubble text) to the buddy character. Safe no-op
 *  when the buddy is hidden or not created. */
export function sendBuddyState(state: BuddyState, text?: string): void {
  if (!buddyWindow || buddyWindow.isDestroyed()) return
  try {
    buddyWindow.webContents.send('buddy:state', { state, text })
  } catch { /* window torn down mid-send */ }
}

// ─── Toggle / lifecycle ───

export function setBuddyEnabled(enabled: boolean): void {
  buddyEnabled = enabled
  saveSetting('buddyEnabled', enabled)

  if (enabled) {
    if (!buddyWindow || buddyWindow.isDestroyed()) createBuddyWindow()
    buddyWindow!.showInactive()
    buddyWindow!.setAlwaysOnTop(true, 'screen-saver')
    startFollowLoop()
  } else {
    stopFollowLoop() // pause polling while hidden — keep CPU at zero
    buddyWindow?.hide()
  }

  for (const cb of enabledChangeListeners) cb()
  console.log('[buddy] enabled:', enabled)
}

export function toggleBuddy(): void {
  setBuddyEnabled(!isBuddyEnabled())
}

/** Called once from main.ts on app ready: registers IPC and shows the buddy
 *  if the saved preference says so. */
export function initBuddy(): void {
  // Renderer→main→buddy relay: Companion (main window) drives the character.
  ipcMain.on('buddy:set-state', (_event, state: BuddyState, text?: string) => {
    sendBuddyState(state, text)
  })
  ipcMain.on('buddy:toggle', () => toggleBuddy())

  if (isBuddyEnabled()) {
    createBuddyWindow()
    // Show once the renderer loaded, so a transparent rectangle never flashes.
    // (did-finish-load, not ready-to-show — the latter is unreliable for
    // transparent windows on macOS.)
    buddyWindow!.webContents.once('did-finish-load', () => {
      if (!isBuddyEnabled() || !buddyWindow || buddyWindow.isDestroyed()) return
      buddyWindow.showInactive()
      startFollowLoop()
    })
  }
}

/** before-quit cleanup — clear the follow interval. */
export function stopBuddy(): void {
  stopFollowLoop()
  enabledChangeListeners = []
}
