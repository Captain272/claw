// Python / packaged-core discovery for spawning Claw Core (see backend.ts).
//
// Packaged builds resolve everything from process.resourcesPath (the bundled
// PyInstaller core in Resources/core-dist); dev builds resolve the repo
// checkout (parent of voice-app, CLAW_REPO override) and always run the repo
// .venv — the bundled binary is never used in dev.
//
// Historical note: this module used to spawn `core.companion` as a child process
// on Cmd+D. The companion now runs in-window (renderer/app/Companion.tsx) against
// the Claw Core server, so only the path/env helpers remain.

import { app } from 'electron'
import path from 'path'
import fs from 'fs'
import os from 'os'

/** Electron resources dir (packaged) or the repo root (dev). */
export function resourcesPath(): string {
  return app.isPackaged ? process.resourcesPath : repoRoot()
}

/** User data dir for a packaged install (~/.claw). */
export function clawUserDir(): string {
  return path.join(os.homedir(), '.claw')
}

/** Repo root that holds .venv + core/. Dev: parent of voice-app. Override with CLAW_REPO. */
export function repoRoot(): string {
  if (process.env.CLAW_REPO) return process.env.CLAW_REPO
  // dev: app.getAppPath() === <repo>/voice-app
  return path.dirname(app.getAppPath())
}

/** Packaged claw-core binary (PyInstaller, scripts/build-core.sh). Dev: always null. */
export function clawCoreBin(): string | null {
  if (!app.isPackaged) return null // dev runs the repo .venv, never the bundle
  const bin = path.join(process.resourcesPath, 'core-dist', 'claw-core', 'claw-core')
  return fs.existsSync(bin) ? bin : null
}

/** Path to the project's Python interpreter, or null if missing. */
export function pythonBin(): string | null {
  const py = path.join(repoRoot(), '.venv', 'bin', 'python')
  return fs.existsSync(py) ? py : null
}

/** Env for spawning Python / packaged-core children (strip Electron/esbuild leakage). */
export function pyEnv(): NodeJS.ProcessEnv {
  const env = { ...process.env }
  delete env.ELECTRON_RUN_AS_NODE
  delete env.ESBUILD_BINARY_PATH
  if (app.isPackaged) {
    // STT model cache — packaged builds never bundle the ~2.5GB parakeet
    // weights; first use downloads them to a user dir. Dev keeps the default
    // HuggingFace cache (~/.cache/huggingface).
    if (!env.HF_HOME) env.HF_HOME = path.join(clawUserDir(), 'models')
    // Finder launches get a minimal PATH (/usr/bin:/bin:...). The core shells
    // out to `ffmpeg` (bundled at Resources/ffmpeg by electron-builder) and
    // `claude` (the CLI brain) — put both within reach.
    const extra = [
      process.resourcesPath, // Resources/ffmpeg
      path.join(os.homedir(), '.claude', 'local'),
      path.join(os.homedir(), '.local', 'bin'),
      '/opt/homebrew/bin',
      '/usr/local/bin',
    ]
    env.PATH = extra.join(':') + (env.PATH ? ':' + env.PATH : '')
  }
  return env
}
