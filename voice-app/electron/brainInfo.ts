// Brain capability probe for onboarding disclosure (REVAMP A3).
// Answers: is Claw Core up, bundled vs dev python, claude CLI, llama-server fallback.

import { spawnSync } from 'child_process'
import fs from 'fs'
import os from 'os'
import path from 'path'
import { clawCoreBin, pythonBin } from './companion'
import { backendHealthy } from './backend'
import { localLLMManager } from './localLLM'

export interface BrainInfo {
  coreHealthy: boolean
  coreMode: 'bundled' | 'python' | 'missing'
  claudeCli: boolean
  claudeCliPath: string | null
  /** Bundled llama-server binary — offline fallback when claude CLI is absent. */
  llamaServer: boolean
}

function probeClaudeCli(): { found: boolean; path: string | null } {
  const which = spawnSync('which', ['claude'], { encoding: 'utf8', timeout: 3000 })
  const p = which.stdout?.trim()
  if (which.status === 0 && p) return { found: true, path: p }
  // Finder-launched apps get a minimal PATH, and Claude Code sometimes
  // installs outside PATH entirely — check the known install locations.
  const candidates = [
    path.join(os.homedir(), '.claude', 'local', 'claude'),
    path.join(os.homedir(), '.local', 'bin', 'claude'),
    '/opt/homebrew/bin/claude',
    '/usr/local/bin/claude',
  ]
  for (const c of candidates) {
    if (fs.existsSync(c)) return { found: true, path: c }
  }
  return { found: false, path: null }
}

export async function getBrainInfo(): Promise<BrainInfo> {
  const bundled = clawCoreBin()
  const py = pythonBin()
  const coreMode = bundled ? 'bundled' as const
    : py ? 'python' as const
      : 'missing' as const
  const cli = probeClaudeCli()
  const coreHealthy = await backendHealthy(2500)
  return {
    coreHealthy,
    coreMode,
    claudeCli: cli.found,
    claudeCliPath: cli.path,
    llamaServer: localLLMManager.isBinaryReady(),
  }
}
