import { useState, useEffect } from 'react'
import { loadHistory, clearHistory, type HistoryEntry } from './convoHistory'

// History — the Claw conversation log. Reads what the Companion persisted
// (renderer localStorage), grouped by day, newest first. It used to read the old
// dictation-sessions DB, which the Companion never wrote to, so it was always
// empty.

function dayLabel(ts: number): string {
  const d = new Date(ts)
  const today = new Date()
  const y = new Date(); y.setDate(today.getDate() - 1)
  const same = (a: Date, b: Date) => a.toDateString() === b.toDateString()
  if (same(d, today)) return 'Today'
  if (same(d, y)) return 'Yesterday'
  return d.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' })
}

function time(ts: number): string {
  return new Date(ts).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
}

export default function History() {
  const [entries, setEntries] = useState<HistoryEntry[]>([])

  useEffect(() => { setEntries(loadHistory()) }, [])

  function handleClear() {
    clearHistory()
    setEntries([])
  }

  if (entries.length === 0) {
    return (
      <div>
        <h2 className="font-display text-[22px] font-bold text-ink tracking-tight mb-6">History</h2>
        <div className="flex flex-col items-center justify-center py-20 text-center">
          <div className="w-20 h-20 rounded-2xl bg-surface-2 border border-border flex items-center justify-center mb-5">
            <svg width="30" height="30" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" className="text-ink-35">
              <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
            </svg>
          </div>
          <p className="font-display font-bold text-ink text-lg mb-1">No conversations yet</p>
          <p className="text-ink-35 text-sm max-w-[280px] leading-relaxed">
            Talk to Claw in the Companion tab and your conversations show up here.
          </p>
        </div>
      </div>
    )
  }

  // newest first, grouped by day
  const byDay: { label: string; rows: HistoryEntry[] }[] = []
  for (const e of [...entries].reverse()) {
    const label = dayLabel(e.ts)
    const head = byDay[byDay.length - 1]
    if (head && head.label === label) head.rows.push(e)
    else byDay.push({ label, rows: [e] })
  }

  return (
    <div>
      <div className="flex items-center justify-between mb-5">
        <h2 className="font-display text-[22px] font-bold text-ink tracking-tight">History</h2>
        <button
          onClick={handleClear}
          className="titlebar-no-drag text-[11px] font-semibold text-ink-35 hover:text-ink px-2.5 py-1 rounded-full hover:bg-white/[0.06] transition-colors"
        >
          Clear
        </button>
      </div>

      <div className="flex flex-col gap-5">
        {byDay.map((group) => (
          <div key={group.label}>
            <p className="text-[10px] font-bold text-ink-35 uppercase tracking-[0.1em] mb-2.5 px-1">{group.label}</p>
            <div className="flex flex-col gap-2">
              {group.rows.map((e, i) => (
                <div key={i} className={`flex ${e.role === 'user' ? 'justify-end' : 'justify-start'}`}>
                  <div className={`max-w-[82%] px-3.5 py-2.5 rounded-2xl text-[13px] leading-snug ${
                    e.role === 'user' ? 'bg-dark text-white' : 'bg-surface-2 border border-border text-ink'}`}>
                    {e.text}
                    <div className={`mt-1 flex items-center gap-2 text-[9px] uppercase tracking-wide ${e.role === 'user' ? 'text-white/40' : 'text-ink-35'}`}>
                      <span>{time(e.ts)}</span>
                      {e.role === 'claw' && e.route && <span>· {e.route}</span>}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}
