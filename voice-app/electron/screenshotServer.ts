// Screenshot server — the bridge that finally makes Claw's screen control work.
//
// The Python core is spawned DETACHED, so macOS treats it as its own responsible
// process and never lends it the app's Screen Recording grant: the core's own
// `screencapture` returns nothing, every session ("turn on Screen Recording"). But
// THIS process — the Electron app, the bundle the user actually granted — holds a
// stable grant and can capture via desktopCapturer. So we serve frames to the core
// over loopback: GET /shot -> a full-screen PNG. The core (pointer.screenshot) asks
// us first, which is what lets the point lane AND the operator loop see anything at
// all. One grant, on the app, survives every core-only rebuild.

import http from 'http'
import { systemPreferences } from 'electron'
import { capturePng } from './clawCore'

const PORT = 8849
let server: http.Server | null = null

/** What macOS ACTUALLY thinks our screen-recording permission is — the ground truth,
 *  independent of whether a capture call happens to succeed. */
function screenStatus(): string {
  try {
    return systemPreferences.getMediaAccessStatus('screen')
  } catch (e) {
    return 'error:' + (e instanceof Error ? e.message : String(e))
  }
}

/** Accessibility trust — the SEPARATE permission that clicking (synthetic mouse
 *  events) and typing (synthetic keys) require. Screen Recording does not cover it.
 *  Pass false so this only READS the status and never pops the prompt. */
function accessibilityStatus(): boolean {
  try {
    return systemPreferences.isTrustedAccessibilityClient(false)
  } catch {
    return false
  }
}

export function startShotServer(): void {
  if (server) return
  console.log('[shot] screen permission (getMediaAccessStatus):', screenStatus())
  server = http.createServer(async (req, res) => {
    if (req.url === '/status') {
      res.writeHead(200, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ screen: screenStatus(), accessibility: accessibilityStatus() }))
      return
    }
    if (req.url === '/shot') {
      console.log('[shot] /shot requested; permission status:', screenStatus())
      const png = await capturePng()
      if (!png) {
        res.writeHead(503)
        res.end()
        return
      }
      res.writeHead(200, { 'Content-Type': 'image/png', 'Content-Length': png.length })
      res.end(png)
      return
    }
    res.writeHead(404)
    res.end()
  })
  server.on('error', (e) => console.error('[shot] server error', e))
  server.listen(PORT, '127.0.0.1', () =>
    console.log('[shot] serving screenshots to the core on 127.0.0.1:' + PORT))
}

export function stopShotServer(): void {
  try {
    server?.close()
  } catch {
    /* already closed */
  }
  server = null
}
