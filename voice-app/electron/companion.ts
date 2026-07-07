// Companion controller — Cmd+D starts/stops the hands-free conversation loop.
//
// The companion is a self-contained Python process (`core.companion`) that does its
// own mic capture, VAD, STT, routing, and TTS. The app's only job is to spawn it on
// the first Cmd+D and kill it on the next. We launch it detached (own process group)
// so killing it also tears down its ffmpeg child — no orphaned mic grabs.

import { spawn, ChildProcess } from 'child_process'
import { app } from 'electron'
import path from 'path'
import fs from 'fs'

let proc: ChildProcess | null = null

/** Repo root that holds .venv + core/. Dev: parent of the app dir. Override with CLAW_REPO. */
export function repoRoot(): string {
  if (process.env.CLAW_REPO) return process.env.CLAW_REPO
  // dev: app.getAppPath() === <repo>/voice-app
  const fromApp = path.dirname(app.getAppPath())
  if (fs.existsSync(path.join(fromApp, '.venv', 'bin', 'python'))) return fromApp
  // last-resort default for this machine
  return '/Users/hamheycto/Documents/trade-bot/job-radar'
}

/** Path to the project's Python interpreter, or null if missing. */
export function pythonBin(): string | null {
  const py = path.join(repoRoot(), '.venv', 'bin', 'python')
  return fs.existsSync(py) ? py : null
}

/** Env for spawning Python children (strip Electron/esbuild leakage). */
export function pyEnv(): NodeJS.ProcessEnv {
  const env = { ...process.env }
  delete env.ELECTRON_RUN_AS_NODE
  delete env.ESBUILD_BINARY_PATH
  return env
}

export function isCompanionRunning(): boolean {
  return !!(proc && !proc.killed && proc.exitCode === null)
}

export function startCompanion(): boolean {
  if (isCompanionRunning()) return true
  const root = repoRoot()
  const py = pythonBin()
  if (!py) {
    console.error('[companion] python venv not found under', root)
    return false
  }
  console.log('[companion] starting:', py, '-m core.companion (cwd', root, ')')
  proc = spawn(py, ['-u', '-m', 'core.companion'], {
    cwd: root,
    env: pyEnv(),
    detached: true,         // own process group → we can kill ffmpeg children too
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  proc.stdout?.on('data', (d) => console.log('[companion]', d.toString().trim()))
  proc.stderr?.on('data', (d) => console.error('[companion:err]', d.toString().trim()))
  proc.on('exit', (code) => {
    console.log('[companion] exited:', code)
    proc = null
  })
  return true
}

export function stopCompanion(): void {
  if (!proc || proc.pid === undefined) return
  console.log('[companion] stopping pid', proc.pid)
  try {
    // negative pid → kill the whole process group (python + ffmpeg)
    process.kill(-proc.pid, 'SIGTERM')
  } catch {
    try { proc.kill('SIGTERM') } catch { /* already gone */ }
  }
  proc = null
}

/** Cmd+D handler: start if idle, stop if running. Returns the new running state. */
export function toggleCompanion(): boolean {
  if (isCompanionRunning()) {
    stopCompanion()
    return false
  }
  startCompanion()
  return true
}
