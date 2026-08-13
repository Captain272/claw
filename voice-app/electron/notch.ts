import { BrowserWindow, screen, app, ipcMain } from 'electron'
import { readFileSync, writeFileSync } from 'fs'
import path from 'path'
import { showMainWindow } from './windowManager'

/* ===============================
   NOTCH ISLAND — ambient status at the notch (HeyClicky parity, Gap 1)

   A frameless, transparent, non-activating BrowserWindow pinned to the TOP-CENTRE
   of the primary display, just under the menu bar / notch. It collapses to a small
   pill when idle and expands into a wider island while Claw is listening, thinking
   or speaking. On Macs with no notch the same code path just sits flush at the top
   centre — it still reads as a status island.

   Window flags are the buddy/overlay pattern (electron/buddy.ts): panel type,
   'screen-saver' level, visible on all workspaces, hidden from Mission Control,
   never focusable, so it never steals focus from what you're typing in.

   CLICK-THROUGH: the window is a wide transparent canvas, so it is created with
   setIgnoreMouseEvents(true) — every click outside the island art passes through to
   the app underneath. To make the island ITSELF clickable we hit-test the cursor
   here in main: the renderer reports its island rect ('notch:rect', window-local,
   whenever it resizes), and a cheap ~16fps loop compares it against
   screen.getCursorScreenPoint(). Cursor on the art → drop the ignore so the island
   is hoverable/clickable (a click opens the main window); cursor off it → restore.

   This is the buddy's cursor-polling approach rather than
   setIgnoreMouseEvents(forward: true) + DOM mouse-moves: forwarded moves never
   arrived in a non-focusable 'panel' window (verified — the hover never fired), so
   polling is the only thing that actually works here. The loop is paused whenever
   the island is hidden, so it costs nothing outside 'notch' mode.

   STATE: rides the SAME 'buddy:set-state' relay the buddy window and the tray pill
   use (ipcMain allows multiple listeners per channel), so the Companion already
   drives it with no changes. 'notch:set-state' is also accepted for callers that
   want to talk to the notch explicitly.

   PRESENCE MODE (settings.json `presenceMode`):
     'notch'      — notch island on   (default; the menu-bar text pill is cleared)
     'menubar'    — notch island off; the existing tray text pill is the status
     'buddy-only' — neither; only the puppy carries state
   The buddy is INDEPENDENT of this (settings.json `buddyEnabled`, tray checkbox) —
   notch = ambient status, buddy = character. They coexist.
================================ */

const isProduction = app.isPackaged

// The window is a fixed transparent canvas; the island grows/shrinks INSIDE it
// with CSS, so we never resize the window (window resizes on macOS are steppy and
// would fight the animation).
const NOTCH_WIDTH = 560
// Tall enough for a PROMPT card (title + body + value chips + actions), not just
// the status pill. The canvas is transparent and click-through everywhere except
// the island art itself, so the extra height costs nothing when nothing is asked.
const NOTCH_HEIGHT = 420
/** How far the island tucks UP under the menu bar / notch bottom edge. */
const TUCK_PX = 4

export type NotchState = 'idle' | 'listening' | 'thinking' | 'speaking' | 'celebrating' | 'error'
export type PresenceMode = 'notch' | 'menubar' | 'buddy-only'

const PRESENCE_MODES: PresenceMode[] = ['notch', 'menubar', 'buddy-only']

/** How often the hover loop hit-tests the cursor against the island (~16fps —
 *  a quarter of the buddy's rate; nothing moves, we're only reading a point). */
const HOVER_POLL_MS = 60

let notchWindow: BrowserWindow | null = null
let presenceMode: PresenceMode | null = null // lazy-loaded from settings
let lastState: NotchState = 'idle'
let lastText: string | undefined
let interactive = false
let modeChangeListeners: Array<(mode: PresenceMode) => void> = []

/** The island's own rect INSIDE the window, as reported by the renderer. Until it
 *  arrives, nothing is hoverable — an empty rect can never contain the cursor. */
let islandRect = { x: 0, y: 0, w: 0, h: 0 }
let hoverInterval: ReturnType<typeof setInterval> | null = null

// ─── Settings persistence (the same settings.json main.ts/buddy.ts use) ───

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
    console.warn('[notch] Failed to persist setting:', err instanceof Error ? err.message : err)
  }
}

export function getPresenceMode(): PresenceMode {
  if (presenceMode === null) {
    const saved = loadSettings().presenceMode
    presenceMode = PRESENCE_MODES.includes(saved as PresenceMode)
      ? (saved as PresenceMode)
      : 'notch' // default: notch pill (+ the buddy, which is its own setting)
  }
  return presenceMode
}

/** main.ts subscribes so it can clear the menu-bar text pill outside 'menubar' mode. */
export function onPresenceModeChanged(cb: (mode: PresenceMode) => void): void {
  modeChangeListeners.push(cb)
}

// ─── Placement ───

/** Top-centre of the PRIMARY display, tucked just under the menu bar / notch.
 *  menuBarHeight is workArea.y - bounds.y: ~38px on a notch MacBook, ~25px
 *  otherwise — so the island hangs out of the notch on notched Macs and sits
 *  flush at the top on every other Mac, from the same numbers. */
function getNotchPosition(): { x: number; y: number } {
  const display = screen.getPrimaryDisplay()
  const { bounds, workArea } = display
  const menuBarHeight = Math.max(0, workArea.y - bounds.y)
  return {
    x: Math.round(bounds.x + (bounds.width - NOTCH_WIDTH) / 2),
    y: Math.round(bounds.y + Math.max(0, menuBarHeight - TUCK_PX))
  }
}

function reposition(): void {
  if (!notchWindow || notchWindow.isDestroyed()) return
  const { x, y } = getNotchPosition()
  notchWindow.setPosition(x, y, false)
}

// ─── Window ───

function createNotchWindow(): BrowserWindow {
  const { x, y } = getNotchPosition()

  notchWindow = new BrowserWindow({
    x,
    y,
    width: NOTCH_WIDTH,
    height: NOTCH_HEIGHT,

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

  // Float above everything (including the menu bar), on every space, invisible to
  // Mission Control — same flags as the buddy/overlay.
  notchWindow.setAlwaysOnTop(true, 'screen-saver')
  notchWindow.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true })
  notchWindow.setFullScreenable(false)
  // Click-through, permanently. The notch is a status display; it never captures clicks
  // (forward:true still lets the island paint a hover). This is what stops reaching for a
  // browser tab / the menu bar from clicking the notch and yanking Claw to the front.
  notchWindow.setIgnoreMouseEvents(true, { forward: true })
  interactive = false
  try {
    notchWindow.setHiddenInMissionControl(true)
  } catch { /* not available on this platform/version */ }

  if (process.env.ELECTRON_RENDERER_URL) {
    notchWindow.loadURL(`${process.env.ELECTRON_RENDERER_URL}/notch/index.html`)
  } else {
    notchWindow.loadFile(path.join(__dirname, '../renderer/notch/index.html'))
  }

  notchWindow.on('closed', () => {
    notchWindow = null
    stopHoverLoop()
  })

  return notchWindow
}

export function getNotchWindow(): BrowserWindow | null {
  return notchWindow
}

// ─── State broadcast ───

/** Push a state (+ optional text) to the island. Safe no-op when it isn't up. */
export function sendNotchState(state: NotchState, text?: string): void {
  lastState = state
  lastText = text
  if (!notchWindow || notchWindow.isDestroyed()) return
  try {
    notchWindow.webContents.send('notch:state', { state, text })
  } catch { /* window torn down mid-send */ }
}

// ─── Prompts in the capsule ───
//
// An interrupt belongs where the user is already looking. The integration pitch
// ("Connect Gmail to Claw") used to render INSIDE the Companion tab, so it only
// existed if you happened to be on that tab — an alert you have to go and find
// is not an alert. It lives in the island now, which is always on screen.
//
// The island reports its own rect on every resize and main hit-tests the cursor
// against it, so a taller card becomes clickable for free — no new plumbing.

let pending: string | null = null

/** Show a question in the capsule. The answer comes back on 'notch:answer'. */
export function askInNotch(prompt: { id: string }): void {
  if (!notchWindow || notchWindow.isDestroyed()) return
  pending = prompt.id
  try {
    notchWindow.webContents.send('notch:ask', prompt)
  } catch { /* window torn down mid-send */ }
}

/** Withdraw a prompt (answered elsewhere, or no longer relevant). */
export function dismissNotchPrompt(id: string): void {
  if (pending && pending !== id) return
  pending = null
  if (!notchWindow || notchWindow.isDestroyed()) return
  try {
    notchWindow.webContents.send('notch:ask', null)
  } catch { /* window torn down mid-send */ }
}

// ─── Hover / click (see the click-through note at the top) ───

function setInteractive(next: boolean): void {
  // STATUS DISPLAY ONLY — the notch must NEVER capture clicks. Its canvas is 560px wide,
  // pinned at the top-center, right over the menu bar and browser tabs; when it captured
  // clicks there, reaching for a tab or menu clicked the notch → opened Claw's window and
  // stole focus (the "Claw pops up while I use other apps" bug). Force permanent
  // click-through: mouse MOVES are forwarded so the island can still paint a hover, but
  // clicks pass straight through to the app underneath. Open Claw from the menu-bar icon
  // or Cmd+D instead.
  if (!notchWindow || notchWindow.isDestroyed()) return
  notchWindow.setIgnoreMouseEvents(true, { forward: true })
  const hovering = next            // purely cosmetic now; no clicks are ever captured
  if (hovering === interactive) return
  interactive = hovering
  try {
    notchWindow.webContents.send('notch:hover', hovering)
  } catch { /* window torn down mid-send */ }
}

/** Is the cursor on the island art (not just anywhere in the transparent canvas)? */
function cursorOnIsland(): boolean {
  if (!notchWindow || notchWindow.isDestroyed() || !notchWindow.isVisible()) return false
  if (islandRect.w <= 0 || islandRect.h <= 0) return false
  const cursor = screen.getCursorScreenPoint()
  const b = notchWindow.getBounds()
  const x = cursor.x - b.x
  const y = cursor.y - b.y
  return x >= islandRect.x && x <= islandRect.x + islandRect.w
    && y >= islandRect.y && y <= islandRect.y + islandRect.h
}

function startHoverLoop(): void {
  if (hoverInterval) return
  hoverInterval = setInterval(() => setInteractive(cursorOnIsland()), HOVER_POLL_MS)
}

function stopHoverLoop(): void {
  if (hoverInterval) {
    clearInterval(hoverInterval)
    hoverInterval = null
  }
  setInteractive(false) // never leave the canvas swallowing clicks while hidden
}

// ─── Mode / lifecycle ───

export function setPresenceMode(mode: PresenceMode): void {
  if (!PRESENCE_MODES.includes(mode)) return
  presenceMode = mode
  saveSetting('presenceMode', mode)

  if (mode === 'notch') {
    if (!notchWindow || notchWindow.isDestroyed()) {
      createNotchWindow()
      notchWindow!.webContents.once('did-finish-load', () => {
        if (getPresenceMode() !== 'notch' || !notchWindow || notchWindow.isDestroyed()) return
        notchWindow.showInactive()
        notchWindow.setAlwaysOnTop(true, 'screen-saver')
        startHoverLoop()
      })
    } else {
      reposition()
      notchWindow.showInactive()
      notchWindow.setAlwaysOnTop(true, 'screen-saver')
      sendNotchState(lastState, lastText)
      startHoverLoop()
    }
  } else {
    stopHoverLoop() // pause polling while hidden — keep CPU at zero
    notchWindow?.hide()
  }

  for (const cb of modeChangeListeners) cb(mode)
  console.log('[notch] presence mode:', mode)
}

/** Called once from main.ts on app ready: registers IPC and shows the island if
 *  the saved preference says so. */
export function initNotch(): void {
  // The island rides the buddy relay — the Companion already emits it, so status
  // reaches the notch with no renderer changes. (ipcMain fans out to every
  // listener, so this doesn't disturb the buddy window or the tray pill.)
  ipcMain.on('buddy:set-state', (_event, state: NotchState, text?: string) => {
    sendNotchState(state, text)
  })
  // …and an explicit channel for callers that want to drive the notch directly.
  ipcMain.on('notch:set-state', (_event, state: NotchState, text?: string) => {
    sendNotchState(state, text)
  })

  // Renderer mounted: hand it the state it missed while loading.
  ipcMain.on('notch:ready', () => sendNotchState(lastState, lastText))

  // ─── Prompts ───
  // Any window can ask a question in the capsule…
  ipcMain.on('notch:ask', (_event, prompt: { id: string }) => {
    if (prompt && prompt.id) askInNotch(prompt)
  })
  ipcMain.on('notch:dismiss', (_event, id: string) => dismissNotchPrompt(id))
  // …and the answer is broadcast to EVERY window, so whoever asked hears it
  // without the notch needing to know who that was.
  ipcMain.on('notch:answer', (_event, payload: { id: string; action: string }) => {
    if (!payload || !payload.id) return
    pending = null
    for (const win of BrowserWindow.getAllWindows()) {
      try {
        win.webContents.send('notch:answer', payload)
      } catch { /* window torn down mid-send */ }
    }
  })

  // The island's own rect inside the window — the hover loop hit-tests against it,
  // so the transparent canvas around the art always stays click-through.
  ipcMain.on('notch:rect', (_event, rect: { x: number; y: number; w: number; h: number }) => {
    if (!rect || ![rect.x, rect.y, rect.w, rect.h].every((n) => Number.isFinite(n))) return
    islandRect = { x: rect.x, y: rect.y, w: rect.w, h: rect.h }
  })

  ipcMain.on('notch:click', () => showMainWindow())

  ipcMain.handle('settings:get-presence-mode', () => getPresenceMode())
  ipcMain.on('settings:presence-mode', (_event, mode: PresenceMode) => setPresenceMode(mode))

  // Resolution / display changes move the notch — follow it.
  screen.on('display-metrics-changed', reposition)
  screen.on('display-added', reposition)
  screen.on('display-removed', reposition)

  if (getPresenceMode() === 'notch') {
    createNotchWindow()
    // Show once the renderer has loaded, so a transparent rectangle never flashes
    // (did-finish-load, not ready-to-show — the latter is unreliable for
    // transparent windows on macOS).
    notchWindow!.webContents.once('did-finish-load', () => {
      if (getPresenceMode() !== 'notch' || !notchWindow || notchWindow.isDestroyed()) return
      notchWindow.showInactive()
      notchWindow.setAlwaysOnTop(true, 'screen-saver')
      startHoverLoop()
    })
  }
}

/** before-quit cleanup. */
export function stopNotch(): void {
  stopHoverLoop()
  modeChangeListeners = []
  screen.removeListener('display-metrics-changed', reposition)
  screen.removeListener('display-added', reposition)
  screen.removeListener('display-removed', reposition)
}
