// Bridge from the dictation front-end to Claw Core (the brain + Obsidian memory).
//
// In "assistant" mode we don't just paste what you said — we send the transcript
// to Claw Core, which answers (fast chat / web research), saves research to the
// Obsidian vault, and SPEAKS the reply server-side via macOS `say`. The app then
// pastes the answer text at the cursor as a bonus.
//
// Toggle with env CLAW_ASSISTANT=0 to fall back to plain dictation.

import http from 'http'
import os from 'os'
import path from 'path'
import fs from 'fs'
import { execFile } from 'child_process'
import { desktopCapturer, screen as elScreen } from 'electron'

const CLAW_URL = process.env.CLAW_CORE_URL || 'http://127.0.0.1:8848'
export const CLAW_ENABLED = process.env.CLAW_ASSISTANT !== '0'
// Capture a screenshot with each request so "explain this / what's on screen"
// works. The core only looks at it when the request references the screen.
export const CLAW_SCREEN = process.env.CLAW_SCREEN !== '0'

/** Capture the whole screen with the `screencapture` CLI.
 *
 * Not desktopCapturer: getSources() throws "Failed to get sources" on this
 * macOS/Electron, permission or not. `screencapture` is the system tool, always
 * current with the OS. It only works from a process that actually holds the Screen
 * Recording grant — which is THIS process (the signed com.hamhey.claw app the user
 * granted), NOT the detached core. It failed here before only because copying the
 * core into the bundle had invalidated the app's signature; a valid signature is
 * what lets macOS honour the grant. Returns the PNG bytes, or null if capture fails. */
function screencapturePng(): Promise<Buffer | null> {
  return new Promise((resolve) => {
    const out = path.join(os.tmpdir(), `claw-cap-${Date.now()}.png`)
    execFile('/usr/sbin/screencapture', ['-x', '-t', 'png', out], (err, _o, stderr) => {
      if (err || !fs.existsSync(out)) {
        console.error('[shot] screencapture FAILED:', (stderr || '').trim() || (err && err.message))
        try { fs.unlinkSync(out) } catch { /* nothing to clean */ }
        return resolve(null)
      }
      try {
        const buf = fs.readFileSync(out)
        console.error('[shot] screencapture OK', buf.length, 'bytes')
        resolve(buf.length ? buf : null)
      } catch { resolve(null) } finally { try { fs.unlinkSync(out) } catch { /* gone */ } }
    })
  })
}

async function desktopCapturerPng(): Promise<Buffer | null> {
  try {
    const d = elScreen.getPrimaryDisplay()
    const sf = d.scaleFactor || 1
    const sources = await desktopCapturer.getSources({
      types: ['screen'],
      thumbnailSize: { width: Math.round(d.size.width * sf), height: Math.round(d.size.height * sf) },
    })
    if (!sources.length) { console.error('[shot] desktopCapturer: 0 sources'); return null }
    const img = sources[0].thumbnail
    if (!img || img.isEmpty()) { console.error('[shot] desktopCapturer: empty thumbnail'); return null }
    const png = img.toPNG()
    console.error('[shot] desktopCapturer OK', png.length, 'bytes')
    return png
  } catch (e) {
    console.error('[shot] desktopCapturer ERR:', e instanceof Error ? e.message : String(e))
    return null
  }
}

export async function capturePng(): Promise<Buffer | null> {
  // Try the in-process API first (correct grant attribution), then the CLI. Both are
  // logged so we can see EXACTLY which one macOS honours for this signed app.
  return (await desktopCapturerPng()) || (await screencapturePng())
}

/** Capture the active screen to a temp PNG. Returns path, or null if not permitted. */
export async function captureScreen(): Promise<string | null> {
  const png = await capturePng()
  if (!png) return null
  const out = path.join(os.tmpdir(), `claw-screen-${Date.now()}.png`)
  try {
    fs.writeFileSync(out, png)
    return out
  } catch {
    return null
  }
}

export interface ClawReply {
  transcript?: string
  answer: string
  speak: string
  route: string
  note_path: string | null
}

/**
 * Send raw recorded audio to Claw Core /listen. The core runs high-accuracy local
 * STT (parakeet), routes the request, saves research to Obsidian, and SPEAKS the
 * reply server-side. Returns {transcript, answer, ...}. Bypasses the app's own STT.
 */
export async function askClawAudio(audio: Buffer, filename = 'clip.webm'): Promise<ClawReply> {
  const form = new FormData()
  form.append('audio', new Blob([new Uint8Array(audio)]), filename)
  form.append('speak', 'true')

  // Attach a screenshot so screen-context questions work. Best-effort.
  if (CLAW_SCREEN) {
    const shot = await captureScreen()
    if (shot) {
      try {
        form.append('image', new Blob([new Uint8Array(fs.readFileSync(shot))]), 'screen.png')
      } finally {
        fs.unlink(shot, () => {})
      }
    }
  }

  const res = await fetch(new URL('/listen', CLAW_URL), { method: 'POST', body: form })
  if (!res.ok) throw new Error(`Claw /listen ${res.status}`)
  return (await res.json()) as ClawReply
}

/** POST a transcript to Claw Core /ask. Server speaks the reply. */
export function askClaw(text: string, opts: { speak?: boolean } = {}): Promise<ClawReply> {
  const body = JSON.stringify({ text, speak: opts.speak !== false })
  const url = new URL('/ask', CLAW_URL)
  return new Promise((resolve, reject) => {
    const req = http.request(
      {
        hostname: url.hostname,
        port: url.port,
        path: url.pathname,
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) },
        timeout: 120_000,
      },
      (res) => {
        let data = ''
        res.on('data', (c) => (data += c))
        res.on('end', () => {
          try {
            resolve(JSON.parse(data) as ClawReply)
          } catch (e) {
            reject(new Error(`Claw Core bad response: ${data.slice(0, 200)}`))
          }
        })
      },
    )
    req.on('error', reject)
    req.on('timeout', () => req.destroy(new Error('Claw Core timeout')))
    req.write(body)
    req.end()
  })
}

/** Liveness check so the UI can warn if the brain isn't running. */
export function clawHealthy(): Promise<boolean> {
  const url = new URL('/health', CLAW_URL)
  return new Promise((resolve) => {
    const req = http.get(
      { hostname: url.hostname, port: url.port, path: url.pathname, timeout: 2000 },
      (res) => {
        res.resume()
        resolve(res.statusCode === 200)
      },
    )
    req.on('error', () => resolve(false))
    req.on('timeout', () => {
      req.destroy()
      resolve(false)
    })
  })
}
