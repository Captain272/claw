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
import { desktopCapturer, screen as elScreen } from 'electron'

const CLAW_URL = process.env.CLAW_CORE_URL || 'http://127.0.0.1:8848'
export const CLAW_ENABLED = process.env.CLAW_ASSISTANT !== '0'
// Capture a screenshot with each request so "explain this / what's on screen"
// works. The core only looks at it when the request references the screen.
export const CLAW_SCREEN = process.env.CLAW_SCREEN !== '0'

/** Capture the whole screen as a PNG buffer via desktopCapturer.
 *
 * This is the ONE place in Claw with a reliable capture. The old path shelled out to
 * `screencapture`, which the detached core can't use at all and which even here was
 * flakier than the proper API. desktopCapturer runs IN this process — the bundle the
 * user actually granted Screen Recording — so it uses that grant directly, no
 * subprocess TCC ambiguity. Returns null when the grant is missing or capture fails. */
export async function capturePng(): Promise<Buffer | null> {
  try {
    const disp = elScreen.getPrimaryDisplay()
    const sf = disp.scaleFactor || 1
    const size = {
      width: Math.round(disp.size.width * sf),
      height: Math.round(disp.size.height * sf),
    }
    const sources = await desktopCapturer.getSources({ types: ['screen'], thumbnailSize: size })
    if (!sources.length) return null
    const img = sources[0].thumbnail
    if (!img || img.isEmpty()) return null
    return img.toPNG()
  } catch {
    return null
  }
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
