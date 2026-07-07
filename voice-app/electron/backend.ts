// Backend supervisor — the app boots its own Python brain so Claw is ONE application.
//
// On launch we spawn `core.server` (FastAPI on 127.0.0.1:8848): the lane router,
// Obsidian memory, STT, point/click — everything the app talks to over /listen and
// /ask. Killed on quit. No separate `./scripts/claw.sh` to run.

import { spawn, ChildProcess } from 'child_process'
import http from 'http'
import { repoRoot, pythonBin, pyEnv } from './companion'

let proc: ChildProcess | null = null
const PORT = 8848

export function backendRunning(): boolean {
  return !!(proc && !proc.killed && proc.exitCode === null)
}

/** Resolve once the brain answers /health, or false after the timeout. */
export function backendHealthy(timeoutMs = 60000): Promise<boolean> {
  const deadline = Date.now() + timeoutMs
  return new Promise((resolve) => {
    const ping = () => {
      const req = http.get(
        { hostname: '127.0.0.1', port: PORT, path: '/health', timeout: 1500 },
        (res) => { res.resume(); res.statusCode === 200 ? resolve(true) : retry() },
      )
      req.on('error', retry)
      req.on('timeout', () => { req.destroy(); retry() })
    }
    const retry = () => (Date.now() < deadline ? setTimeout(ping, 1000) : resolve(false))
    ping()
  })
}

export async function startBackend(): Promise<boolean> {
  // already up (this run or a leftover process)? reuse it.
  if (await backendHealthy(1500)) {
    console.log('[backend] brain already healthy on :' + PORT)
    return true
  }
  const py = pythonBin()
  if (!py) { console.error('[backend] python venv not found under', repoRoot()); return false }

  console.log('[backend] starting core.server …')
  proc = spawn(py, ['-u', '-m', 'core.server'], {
    cwd: repoRoot(), env: pyEnv(), detached: true, stdio: ['ignore', 'pipe', 'pipe'],
  })
  proc.stdout?.on('data', (d) => console.log('[backend]', d.toString().trim()))
  proc.stderr?.on('data', (d) => console.error('[backend:err]', d.toString().trim()))
  proc.on('exit', (c) => { console.log('[backend] exited:', c); proc = null })

  const ok = await backendHealthy()
  console.log('[backend] healthy:', ok)
  return ok
}

export function stopBackend(): void {
  if (!proc || proc.pid === undefined) return
  console.log('[backend] stopping pid', proc.pid)
  try { process.kill(-proc.pid, 'SIGTERM') }
  catch { try { proc.kill('SIGTERM') } catch { /* gone */ } }
  proc = null
}
