import { Tray, Menu, nativeImage, NativeImage, app, ipcMain } from 'electron'
import path from 'path'
import { existsSync } from 'fs'
import { showMainWindow } from './windowManager'
import { isBuddyEnabled, setBuddyEnabled, onBuddyEnabledChanged } from './buddy'

let tray: Tray | null = null
let animTimer: ReturnType<typeof setInterval> | null = null
let animFrame = 0

// Pre-generated animation frames
let idleIcon: NativeImage | null = null
let dictationFrames: NativeImage[] = []
let instructionFrames: NativeImage[] = []

const ICON_SIZE = 18
const FRAME_COUNT = 8

const SCALE = 2 // render @2x for crisp Retina menu-bar rendering

// The "un" template, tightly cropped, at ICON_SIZE*SCALE — alpha only, RGB=0.
// Built once from the bundled menubar-icon.png (white "un" on a black square).
let baseGlyph: { buf: Buffer; w: number; h: number } | null = null

function getMenubarSourcePath(): string | null {
  const candidates = [
    path.join(process.resourcesPath || '', 'menubar-icon.png'),
    path.join(app.getAppPath(), 'resources', 'menubar-icon.png'),
    path.join(__dirname, '..', '..', 'resources', 'menubar-icon.png'),
  ]
  return candidates.find((c) => existsSync(c)) || null
}

/**
 * Load the app icon, isolate the "un" mark (white shape on a black square),
 * crop it tight, and produce an alpha-only template bitmap. As a template
 * image macOS tints it: white on a dark menu bar, black on a light one.
 */
function buildBaseGlyph(): void {
  const src = getMenubarSourcePath()
  if (!src) {
    console.error('[tray] menubar-icon.png not found — falling back to dot')
    return
  }
  const img = nativeImage.createFromPath(src)
  const { width: sw, height: sh } = img.getSize()
  const bmp = img.toBitmap() // BGRA, premultiplied

  // alpha = luminance × source-alpha → keeps only the bright "un", drops the
  // black square (low luminance) and the transparent corners.
  const alpha = new Uint8Array(sw * sh)
  let minX = sw, minY = sh, maxX = 0, maxY = 0
  for (let p = 0; p < sw * sh; p++) {
    const b = bmp[p * 4], g = bmp[p * 4 + 1], r = bmp[p * 4 + 2], sa = bmp[p * 4 + 3]
    const lum = (0.299 * r + 0.587 * g + 0.114 * b) * (sa / 255)
    const a = lum > 40 ? Math.min(255, Math.round(lum)) : 0
    alpha[p] = a
    if (a > 24) {
      const x = p % sw, y = (p / sw) | 0
      if (x < minX) minX = x; if (x > maxX) maxX = x
      if (y < minY) minY = y; if (y > maxY) maxY = y
    }
  }
  if (maxX < minX) return // nothing found

  // Crop to the mark, then letterbox into a square with a little padding so it
  // sits nicely in the menu bar.
  const cropW = maxX - minX + 1, cropH = maxY - minY + 1
  const target = ICON_SIZE * SCALE
  const pad = Math.round(target * 0.12)
  const inner = target - pad * 2
  const k = Math.min(inner / cropW, inner / cropH)
  const drawW = Math.round(cropW * k), drawH = Math.round(cropH * k)
  const offX = ((target - drawW) / 2) | 0, offY = ((target - drawH) / 2) | 0

  const out = Buffer.alloc(target * target * 4)
  for (let y = 0; y < drawH; y++) {
    for (let x = 0; x < drawW; x++) {
      const sx = minX + Math.min(cropW - 1, Math.floor(x / k))
      const sy = minY + Math.min(cropH - 1, Math.floor(y / k))
      const a = alpha[sy * sw + sx]
      const di = ((offY + y) * target + (offX + x)) * 4
      out[di] = 0; out[di + 1] = 0; out[di + 2] = 0; out[di + 3] = a
    }
  }
  baseGlyph = { buf: out, w: target, h: target }
}

/** A template image of the "un" mark at the given opacity. */
function glyphAt(alpha: number): NativeImage {
  if (!baseGlyph) {
    // Fallback: simple filled dot if the asset failed to load.
    const s = ICON_SIZE * SCALE, b = Buffer.alloc(s * s * 4), c = s / 2, rad = s * 0.28
    for (let y = 0; y < s; y++) for (let x = 0; x < s; x++) {
      const dx = x - c + 0.5, dy = y - c + 0.5, i = (y * s + x) * 4
      b[i + 3] = Math.sqrt(dx * dx + dy * dy) < rad ? Math.round(alpha * 255) : 0
    }
    const fb = nativeImage.createFromBuffer(b, { width: s, height: s, scaleFactor: SCALE })
    fb.setTemplateImage(true)
    return fb
  }
  const { buf, w, h } = baseGlyph
  const out = Buffer.from(buf) // copy
  for (let p = 0; p < w * h; p++) out[p * 4 + 3] = Math.round(out[p * 4 + 3] * alpha)
  const img = nativeImage.createFromBuffer(out, { width: w, height: h, scaleFactor: SCALE })
  img.setTemplateImage(true)
  return img
}

/** Pulse frames — the "un" fades in and out while recording. */
function generateUPulseFrames(): NativeImage[] {
  const frames: NativeImage[] = []
  for (let f = 0; f < FRAME_COUNT; f++) {
    const t = f / FRAME_COUNT
    const alpha = 0.4 + 0.6 * (0.5 + 0.5 * Math.sin(t * Math.PI * 2)) // 0.4 → 1.0
    frames.push(glyphAt(alpha))
  }
  return frames
}

export function createTray(): void {
  buildBaseGlyph()

  // Static idle icon: the "un" mark (template image, tints with the menu bar)
  idleIcon = glyphAt(1)

  // Recording: the "un" pulses
  dictationFrames = generateUPulseFrames()
  instructionFrames = generateUPulseFrames()

  tray = new Tray(idleIcon)
  tray.setToolTip('Claw')

  tray.setContextMenu(buildContextMenu())
  // Keep the "Show buddy" checkbox in sync when the buddy is toggled over IPC.
  onBuddyEnabledChanged(() => tray?.setContextMenu(buildContextMenu()))
  tray.on('click', () => showMainWindow())

  // Menu-bar status pill (REVAMP §2.4): mirror the buddy's state next to the
  // icon so users who hide the puppy still see what Claw is doing. Rides the
  // same 'buddy:set-state' relay the buddy window uses (ipcMain allows
  // multiple listeners per channel, so this doesn't disturb the buddy).
  ipcMain.on('buddy:set-state', (_event, state: string) => {
    pillState = state
    refreshStatusPill()
  })
  refreshStatusPill()
}

// ─── Menu-bar status pill ───

let pillState = 'idle'
let pillOffline = false

const PILL_TITLES: Record<string, string> = {
  listening: '● Listening',
  thinking: '◌ Thinking',
  speaking: '◍ Speaking'
}

function refreshStatusPill(): void {
  if (!tray) return
  // Offline wins; idle/celebrating/error show no text (invisible until needed).
  const title = pillOffline ? '○ Offline' : PILL_TITLES[pillState] || ''
  try {
    tray.setTitle(title, { fontType: 'monospacedDigit' })
  } catch { /* setTitle is macOS-only */ }
}

/** Fed by main.ts's claw:health poll — offline overrides the state text. */
export function setTrayClawHealth(healthy: boolean): void {
  pillOffline = !healthy
  refreshStatusPill()
}

function buildContextMenu(): Menu {
  return Menu.buildFromTemplate([
    { label: 'Open Claw', click: () => showMainWindow() },
    {
      label: 'Show buddy',
      type: 'checkbox',
      checked: isBuddyEnabled(),
      click: (item) => setBuddyEnabled(item.checked)
    },
    { type: 'separator' },
    { label: 'Quit', click: () => app.quit() }
  ])
}

/** Start pulsing animation on the tray icon */
export function setTrayRecording(mode: 'dictation' | 'instruction'): void {
  if (!tray) return

  stopTrayAnimation()

  const frames = mode === 'dictation' ? dictationFrames : instructionFrames
  animFrame = 0

  animTimer = setInterval(() => {
    if (!tray || frames.length === 0) return
    tray.setImage(frames[animFrame % frames.length])
    animFrame++
  }, 120) // ~8fps pulse
}

/** Stop animation and return to idle icon */
export function setTrayIdle(): void {
  stopTrayAnimation()
  if (tray && idleIcon) {
    tray.setImage(idleIcon)
  }
}

function stopTrayAnimation(): void {
  if (animTimer) {
    clearInterval(animTimer)
    animTimer = null
  }
  animFrame = 0
}

export function getTray(): Tray | null {
  return tray
}
