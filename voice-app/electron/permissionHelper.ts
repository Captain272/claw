// Floating "I'm Claw — drag me into the list" helper (HeyClicky-style).
//
// macOS Screen Recording / Accessibility panes often leave users stuck: the
// app isn't in the list yet, so there's nothing to toggle. This small always-
// on-top chip sits over System Settings with a draggable Claw.app row so the
// user can drop it into the list (Accessibility has +; Screen Recording
// usually lists the app after we also poke desktopCapturer — see permissions.ts).

import { BrowserWindow, screen, app, ipcMain, nativeImage } from 'electron'
import path from 'path'
import fs from 'fs'

const isProduction = app.isPackaged
const HELPER_W = 340
const HELPER_H = 116

export type PermissionHelperKind = 'screen' | 'accessibility'

let helperWindow: BrowserWindow | null = null
let activeKind: PermissionHelperKind | null = null
let helperReadyResolve: (() => void) | null = null
let helperReadyPromise: Promise<void> = new Promise<void>((resolve) => {
  helperReadyResolve = resolve
})

function markReady(): void {
  if (helperReadyResolve) {
    helperReadyResolve()
    helperReadyResolve = null
  }
}

function resetReady(): void {
  if (helperReadyResolve) return
  helperReadyPromise = new Promise<void>((resolve) => {
    helperReadyResolve = resolve
  })
}

/** Path to the .app bundle TCC / System Settings will recognize. */
export function clawAppBundlePath(): string {
  // …/Claw.app/Contents/MacOS/Claw  →  …/Claw.app
  // (dev: Electron.app — that's what actually shows in the privacy list)
  return path.resolve(process.execPath, '..', '..', '..')
}

function dragIcon(): Electron.NativeImage {
  const candidates = [
    path.join(process.resourcesPath || '', 'menubar-icon.png'),
    path.join(app.getAppPath(), 'resources', 'menubar-icon.png'),
    path.join(__dirname, '..', '..', 'resources', 'menubar-icon.png'),
  ]
  for (const p of candidates) {
    if (fs.existsSync(p)) {
      const img = nativeImage.createFromPath(p)
      if (!img.isEmpty()) return img.resize({ width: 32, height: 32 })
    }
  }
  return nativeImage.createEmpty()
}

function createHelperWindow(): BrowserWindow {
  const display = screen.getPrimaryDisplay()
  const { workArea } = display
  const x = Math.round(workArea.x + (workArea.width - HELPER_W) / 2)
  const y = Math.round(workArea.y + workArea.height - HELPER_H - 28)

  helperWindow = new BrowserWindow({
    x,
    y,
    width: HELPER_W,
    height: HELPER_H,
    frame: false,
    transparent: true,
    resizable: false,
    hasShadow: true,
    skipTaskbar: true,
    focusable: true,
    show: false,
    type: 'panel',
    alwaysOnTop: true,
    webPreferences: {
      preload: path.join(__dirname, '../preload/preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      devTools: !isProduction,
    },
  })

  helperWindow.setAlwaysOnTop(true, 'screen-saver')
  helperWindow.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true })
  helperWindow.setFullScreenable(false)
  try {
    helperWindow.setHiddenInMissionControl(true)
  } catch { /* older macOS */ }

  if (process.env.ELECTRON_RENDERER_URL) {
    helperWindow.loadURL(`${process.env.ELECTRON_RENDERER_URL}#/permission-helper`)
  } else {
    helperWindow.loadFile(path.join(__dirname, '../renderer/index.html'), {
      hash: '/permission-helper',
    })
  }

  helperWindow.webContents.on('did-start-loading', resetReady)
  helperWindow.webContents.on('did-finish-load', markReady)
  helperWindow.on('closed', () => {
    helperWindow = null
    resetReady()
  })

  return helperWindow
}

export async function showPermissionHelper(kind: PermissionHelperKind): Promise<void> {
  if (process.platform !== 'darwin') return
  activeKind = kind
  if (!helperWindow || helperWindow.isDestroyed()) createHelperWindow()
  await helperReadyPromise
  if (!helperWindow || helperWindow.isDestroyed()) return

  // Claw always speaks as Claw — but the ROW has to carry the name macOS will
  // actually print in the privacy list, which in a dev checkout is "Electron"
  // (the bundle really is Electron.app). Conflating the two made the card
  // introduce itself as "I'm Electron", which is both odd and off-brand.
  const appName = app.isPackaged ? 'Claw' : 'Electron'
  const isDev = !app.isPackaged
  // CLAW's icon, deliberately — not the bundle's. Asking macOS for the dev
  // bundle's icon (app.getFileIcon on Electron.app) hands back a blank square,
  // and even when it doesn't, showing Electron's atom on Claw's own card is a
  // brand leak. The NAME carries findability; the ICON carries identity.
  let iconDataUrl = ''
  const icon = dragIcon()
  if (!icon.isEmpty()) iconDataUrl = icon.toDataURL()
  helperWindow.webContents.send('permission-helper:show', { kind, appName, isDev, iconDataUrl })
  helperWindow.showInactive()
  helperWindow.setAlwaysOnTop(true, 'screen-saver')
  helperWindow.moveTop()
}

export function hidePermissionHelper(): void {
  activeKind = null
  if (!helperWindow || helperWindow.isDestroyed()) return
  helperWindow.hide()
}

/** Called from the permissions status poll — dismiss when the active grant lands. */
export function dismissHelperIfGranted(status: {
  screen: string
  accessibility: boolean
}): void {
  if (!activeKind) return
  if (activeKind === 'screen' && status.screen === 'granted') hidePermissionHelper()
  if (activeKind === 'accessibility' && status.accessibility) hidePermissionHelper()
}

export function registerPermissionHelperIPC(): void {
  ipcMain.on('permission-helper:ready', () => markReady())
  ipcMain.on('permission-helper:dismiss', () => hidePermissionHelper())
  ipcMain.on('permission-helper:drag-start', (event) => {
    const file = clawAppBundlePath()
    if (!fs.existsSync(file)) {
      console.warn('[permission-helper] app bundle missing:', file)
      return
    }
    event.sender.startDrag({ file, icon: dragIcon() })
  })
}
