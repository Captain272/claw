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
import { capturePng } from './clawCore'

const PORT = 8849
let server: http.Server | null = null

export function startShotServer(): void {
  if (server) return
  server = http.createServer(async (req, res) => {
    if (req.url === '/shot') {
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
