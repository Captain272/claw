import { screen, BrowserWindow } from 'electron'
import { getNotchWindow } from './notch'
import { getBuddyWindow } from './buddy'

// The ambient surfaces — the notch capsule and the cursor buddy — fade away after
// a beat of no mouse movement, and snap back the instant the cursor moves. Present
// when you reach for them, invisible when you're heads-down.
//
// One rule holds them open regardless of the mouse: while Claw is actually DOING
// something (listening / thinking / speaking), they stay visible — that's exactly
// when you want to see the state.
//
// Both windows already poll the cursor for their own reasons (the notch for hover
// hit-testing, the buddy to follow it), so watching movement here is free.

const POLL_MS = 250
const IDLE_HIDE_MS = 3500
const FADE_STEP = 0.14          // conceal fade ~0.15s; reveal is instant

let last = { x: -1, y: -1 }
let lastMoveAt = Date.now()
let busy = false
let concealed = false
let poll: ReturnType<typeof setInterval> | null = null
const fades = new WeakMap<BrowserWindow, ReturnType<typeof setInterval>>()

function surfaces(): BrowserWindow[] {
  return [getNotchWindow(), getBuddyWindow()].filter(
    (w): w is BrowserWindow => !!w && !w.isDestroyed())
}

function fadeTo(win: BrowserWindow, target: number, instant = false): void {
  const prev = fades.get(win)
  if (prev) clearInterval(prev)
  if (instant) { try { win.setOpacity(target) } catch { /* torn down */ } return }
  const step = setInterval(() => {
    if (win.isDestroyed()) { clearInterval(step); return }
    const cur = win.getOpacity()
    const next = target > cur ? Math.min(target, cur + FADE_STEP)
                              : Math.max(target, cur - FADE_STEP)
    try { win.setOpacity(next) } catch { /* torn down */ }
    if (Math.abs(next - target) < 0.001) clearInterval(step)
  }, 16)
  fades.set(win, step)
}

function reveal(instant: boolean): void {
  concealed = false
  for (const w of surfaces()) fadeTo(w, 1, instant)
}

function conceal(): void {
  if (concealed) return
  concealed = true
  for (const w of surfaces()) fadeTo(w, 0)
}

function tick(): void {
  const p = screen.getCursorScreenPoint()
  if (p.x !== last.x || p.y !== last.y) {
    last = p
    lastMoveAt = Date.now()
    if (concealed) reveal(true)   // snap back instantly so the buddy never lags
  } else if (!busy && Date.now() - lastMoveAt > IDLE_HIDE_MS) {
    conceal()
  }
}

/** Claw's state, from the buddy:set-state relay. While busy the surfaces stay put
 *  no matter how still the mouse is. */
export function noteAmbientState(state: string): void {
  busy = state !== 'idle' && state !== 'error'
  if (busy && concealed) reveal(true)
}

export function startAmbientIdle(): void {
  if (poll) return
  try { last = screen.getCursorScreenPoint() } catch { /* no display yet */ }
  poll = setInterval(tick, POLL_MS)
}

export function stopAmbientIdle(): void {
  if (poll) { clearInterval(poll); poll = null }
  reveal(true)   // never leave a surface stuck invisible
}
