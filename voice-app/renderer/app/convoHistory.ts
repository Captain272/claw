// Claw conversation history — persisted locally so the History tab has something
// to show. The Companion talks to Claw Core directly and never touched the old
// dictation-sessions DB the History tab read, so History was always empty.
//
// Renderer-local (localStorage): the Companion and History live in the same
// window, so no IPC or core endpoint is needed. Capped so it can't grow forever.

export type HistoryEntry = {
  ts: number
  role: 'user' | 'claw'
  text: string
  route?: string
}

const KEY = 'claw_convo_history'
const MAX = 500

export function appendHistory(role: 'user' | 'claw', text: string, route?: string): void {
  const t = (text || '').trim()
  if (!t) return
  try {
    const list: HistoryEntry[] = JSON.parse(localStorage.getItem(KEY) || '[]')
    list.push({ ts: Date.now(), role, text: t, route })
    if (list.length > MAX) list.splice(0, list.length - MAX)
    localStorage.setItem(KEY, JSON.stringify(list))
  } catch { /* private mode / quota — history is best-effort, never fatal */ }
}

export function loadHistory(): HistoryEntry[] {
  try {
    const list = JSON.parse(localStorage.getItem(KEY) || '[]')
    return Array.isArray(list) ? list : []
  } catch { return [] }
}

export function clearHistory(): void {
  try { localStorage.removeItem(KEY) } catch { /* ignore */ }
}
