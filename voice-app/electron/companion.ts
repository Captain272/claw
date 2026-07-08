// Python environment helpers for spawning Claw Core (see backend.ts).
//
// Historical note: this module used to spawn `core.companion` as a child process
// on Cmd+D. The companion now runs in-window (renderer/app/Companion.tsx) against
// the Claw Core server, so only the repo/python discovery helpers remain.

import { app } from 'electron'
import path from 'path'
import fs from 'fs'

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
