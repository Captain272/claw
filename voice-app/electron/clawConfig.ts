// Read/write ~/.claw/config.yaml from the Electron main process (REVAMP A3).
// Only touches vault_path — the Python core owns the rest of the schema.

import fs from 'fs'
import os from 'os'
import path from 'path'
import { clawUserDir, repoRoot, resourcesPath } from './companion'

const DEFAULT_VAULT = path.join(os.homedir(), 'Documents', 'ClawNotes')

export function userConfigPath(): string {
  return path.join(clawUserDir(), 'config.yaml')
}

function defaultTemplatePath(): string | null {
  const candidates = [
    path.join(resourcesPath(), 'core-dist', 'claw-core', '_internal', 'core', 'default_config.yaml'),
    path.join(repoRoot(), 'core', 'default_config.yaml'),
  ]
  for (const c of candidates) {
    if (fs.existsSync(c)) return c
  }
  return null
}

/** Seed ~/.claw/config.yaml from the bundled template when missing. */
export function ensureUserConfig(): void {
  const dest = userConfigPath()
  if (fs.existsSync(dest)) return
  const template = defaultTemplatePath()
  if (!template) {
    throw new Error('default_config.yaml not found — cannot seed user config')
  }
  fs.mkdirSync(clawUserDir(), { recursive: true })
  fs.copyFileSync(template, dest)
}

function expandHome(p: string): string {
  return p.startsWith('~') ? path.join(os.homedir(), p.slice(1)) : p
}

function toYamlPath(p: string): string {
  const home = os.homedir()
  if (p.startsWith(home)) return '~' + p.slice(home.length)
  return p.includes(' ') ? JSON.stringify(p) : p
}

/** Current vault_path from ~/.claw/config.yaml, or the packaged default. */
export function getVaultPath(): string {
  const cfg = userConfigPath()
  if (!fs.existsSync(cfg)) return DEFAULT_VAULT
  const text = fs.readFileSync(cfg, 'utf8')
  const m = text.match(/^vault_path:\s*(.+)$/m)
  if (!m) return DEFAULT_VAULT
  let raw = m[1].trim()
  if ((raw.startsWith('"') && raw.endsWith('"')) || (raw.startsWith("'") && raw.endsWith("'"))) {
    raw = raw.slice(1, -1)
  }
  return expandHome(raw)
}

/** Persist vault_path and create the folder. Seeds config from template if needed. */
export function setVaultPath(vaultPath: string): void {
  ensureUserConfig()
  const resolved = path.resolve(expandHome(vaultPath.trim()))
  fs.mkdirSync(resolved, { recursive: true })
  const cfg = userConfigPath()
  let text = fs.readFileSync(cfg, 'utf8')
  const line = `vault_path: ${toYamlPath(resolved)}`
  text = /^vault_path:/m.test(text)
    ? text.replace(/^vault_path:.*$/m, line)
    : `${line}\n${text}`
  fs.writeFileSync(cfg, text)
}
