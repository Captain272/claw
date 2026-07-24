// Backend supervisor — the app boots its own Claw Core so Claw is ONE application.
//
// On launch we spawn either the packaged claw-core binary (PyInstaller, shipped in
// extraResources) or `python -m core.server` in a dev checkout. FastAPI on
// 127.0.0.1:8848 — lane router, Obsidian memory, STT, point/click. Killed on quit.

import { spawn, ChildProcess } from 'child_process'
import http from 'http'
import { clawCoreBin, pythonBin, pyEnv, repoRoot } from './companion'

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

  // CLAW_SHOT_URL: where the core fetches screenshots — this app's loopback shot
  // server (startShotServer). The detached core can't capture its own screen.
  const env = { ...pyEnv(), CLAW_PORT: String(PORT),
                CLAW_SHOT_URL: 'http://127.0.0.1:8849/shot' }
  const bin = clawCoreBin()

  if (bin) {
    console.log('[backend] starting packaged claw-core …', bin)
    proc = spawn(bin, [], {
      env, detached: true, stdio: ['ignore', 'pipe', 'pipe'],
    })
  } else {
    const py = pythonBin()
    if (!py) {
      console.error('[backend] no packaged core and no .venv python under', repoRoot())
      return false
    }
    console.log('[backend] starting core.server (dev) …')
    proc = spawn(py, ['-u', '-m', 'core.server'], {
      cwd: repoRoot(), env, detached: true, stdio: ['ignore', 'pipe', 'pipe'],
    })
  }

  proc.stdout?.on('data', (d) => console.log('[backend]', d.toString().trim()))
  proc.stderr?.on('data', (d) => console.error('[backend:err]', d.toString().trim()))
  proc.on('exit', (c) => { console.log('[backend] exited:', c); proc = null })

  const ok = await backendHealthy(120000) // STT warmup can take ~30s on first boot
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

/** Stop and relaunch — needed after ~/.claw/config.yaml changes (vault picker). */
export async function restartBackend(): Promise<boolean> {
  stopBackend()
  // brief pause so :8848 frees before we respawn
  await new Promise((r) => setTimeout(r, 500))
  return startBackend()
}
