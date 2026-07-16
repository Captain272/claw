import { useState, useEffect, useCallback } from 'react'

/**
 * Agents — the saved-agent library (core/agents.py, ~/.claw/agents/*.md).
 *
 * A saved agent is a NAMED, re-runnable, schedulable background job: the card
 * shows what it does, when it next fires, and what it actually did last time.
 * Everything here is the core's HTTP API; the renderer holds no agent state of
 * its own beyond the form.
 */

const BRAIN = 'http://127.0.0.1:8848'

interface RunEntry {
  job_id: string | null
  trigger: 'manual' | 'schedule' | 'catchup'
  started: number | null
  finished: number | null
  ok: boolean
  status: string
  summary: string
  note_path: string | null
  scheduled_for?: number
  late_by?: number
}

interface Agent {
  id: string
  name: string
  description: string
  schedule: string | null
  schedule_human: string
  enabled: boolean
  created: string
  running: boolean
  runs: number
  next_run: number | null
  last_run: number | null
  last_ok: boolean | null
  last_status: string | null
  last_result: string | null
  last_note_path: string | null
  prompt?: string
  history?: RunEntry[]
}

interface Scheduler {
  running: boolean
  enabled: boolean
  tick_seconds: number
  catchup: boolean
}

type Draft = {
  id: string | null           // null = creating, otherwise editing
  name: string
  description: string
  schedule: string
  prompt: string
}

const EMPTY_DRAFT: Draft = { id: null, name: '', description: '', schedule: '', prompt: '' }

export default function Agents() {
  const [agents, setAgents] = useState<Agent[]>([])
  const [scheduler, setScheduler] = useState<Scheduler | null>(null)
  const [offline, setOffline] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [busy, setBusy] = useState<string | null>(null)   // agent id with an action in flight
  const [saving, setSaving] = useState(false)
  const [authoring, setAuthoring] = useState(false)
  const [expanded, setExpanded] = useState<string | null>(null)
  const [history, setHistory] = useState<Record<string, RunEntry[]>>({})
  const [msg, setMsg] = useState<{ text: string; type: 'ok' | 'err' } | null>(null)

  const load = useCallback(async () => {
    try {
      const res = await fetch(`${BRAIN}/agents`, { signal: AbortSignal.timeout(4000) })
      const data = await res.json()
      setAgents(data.agents || [])
      setScheduler(data.scheduler || null)
      setOffline(false)
    } catch {
      setOffline(true)          // core isn't up — say so instead of showing an empty library
    } finally {
      setLoaded(true)
    }
  }, [])

  useEffect(() => {
    load()
    // a running agent takes 60-300s; poll so "Running…" and the history resolve
    // themselves without the user reaching for a refresh button
    const t = setInterval(load, 5000)
    return () => clearInterval(t)
  }, [load])

  function flash(text: string, type: 'ok' | 'err' = 'ok') {
    setMsg({ text, type })
    setTimeout(() => setMsg(null), 4000)
  }

  async function api(path: string, init?: RequestInit) {
    const res = await fetch(`${BRAIN}${path}`, {
      headers: { 'content-type': 'application/json' },
      signal: AbortSignal.timeout(120000),
      ...init,
    })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) throw new Error(data?.error || `request failed (${res.status})`)
    return data
  }

  async function handleRun(a: Agent) {
    setBusy(a.id)
    try {
      await api(`/agents/${a.id}/run`, { method: 'POST' })
      flash(`${a.name} is running in the background — Claw will tell you when it's done.`)
      load()
    } catch (e) {
      flash(String(e instanceof Error ? e.message : e), 'err')
    } finally {
      setBusy(null)
    }
  }

  async function handleToggle(a: Agent) {
    setBusy(a.id)
    try {
      await api(`/agents/${a.id}/${a.enabled ? 'disable' : 'enable'}`, { method: 'POST' })
      load()
    } catch (e) {
      flash(String(e instanceof Error ? e.message : e), 'err')
    } finally {
      setBusy(null)
    }
  }

  async function handleDelete(a: Agent) {
    if (!confirm(`Delete "${a.name}"? Its run history goes too.`)) return
    setBusy(a.id)
    try {
      await api(`/agents/${a.id}`, { method: 'DELETE' })
      flash(`Deleted ${a.name}.`)
      load()
    } catch (e) {
      flash(String(e instanceof Error ? e.message : e), 'err')
    } finally {
      setBusy(null)
    }
  }

  async function handleEdit(a: Agent) {
    try {
      const full: Agent = await api(`/agents/${a.id}`)
      setDraft({
        id: full.id,
        name: full.name,
        description: full.description,
        schedule: full.schedule || '',
        prompt: full.prompt || '',
      })
    } catch (e) {
      flash(String(e instanceof Error ? e.message : e), 'err')
    }
  }

  async function handleSave() {
    if (!draft || saving) return
    if (!draft.name.trim() || !draft.prompt.trim()) return
    setSaving(true)
    try {
      const payload = {
        name: draft.name.trim(),
        description: draft.description.trim(),
        schedule: draft.schedule.trim() || null,
        prompt: draft.prompt.trim(),
      }
      if (draft.id) {
        await api(`/agents/${draft.id}`, { method: 'PUT', body: JSON.stringify(payload) })
        flash(`Saved ${payload.name}.`)
      } else {
        await api('/agents', { method: 'POST', body: JSON.stringify(payload) })
        flash(`Saved ${payload.name}.`)
      }
      setDraft(null)
      load()
    } catch (e) {
      flash(String(e instanceof Error ? e.message : e), 'err')
    } finally {
      setSaving(false)
    }
  }

  /** "Let Claw write it" — the same authoring path the voice lane uses. */
  async function handleAuthor() {
    if (!draft || authoring) return
    const request = draft.description.trim() || draft.name.trim()
    if (!request) {
      flash('Describe what the agent should do first.', 'err')
      return
    }
    setAuthoring(true)
    try {
      const a: Agent = await api('/agents/author', {
        method: 'POST',
        body: JSON.stringify({ request }),
      })
      setDraft(null)
      flash(`Claw wrote ${a.name}${a.schedule_human ? ` — ${a.schedule_human}` : ''}.`)
      load()
    } catch (e) {
      flash(String(e instanceof Error ? e.message : e), 'err')
    } finally {
      setAuthoring(false)
    }
  }

  async function toggleHistory(a: Agent) {
    if (expanded === a.id) {
      setExpanded(null)
      return
    }
    setExpanded(a.id)
    try {
      const data = await api(`/agents/${a.id}/history`)
      setHistory((h) => ({ ...h, [a.id]: data.history || [] }))
    } catch {
      setHistory((h) => ({ ...h, [a.id]: [] }))
    }
  }

  const scheduled = agents.filter((a) => a.schedule && a.enabled).length

  return (
    <div className="max-w-lg">
      <div className="flex items-start justify-between mb-6">
        <div>
          <h2 className="font-display text-[22px] font-bold text-ink tracking-tight">Agents</h2>
          <p className="text-[12px] text-ink-60 mt-1">
            Save an agent once, run it whenever — or put it on a schedule.
          </p>
        </div>
        <button
          onClick={() => setDraft({ ...EMPTY_DRAFT })}
          className="px-4 py-2 rounded-full bg-accent text-white text-[12px] font-semibold shadow-sm hover:opacity-90 transition-opacity whitespace-nowrap"
        >
          New agent
        </button>
      </div>

      {msg && (
        <div
          className={`mb-3 px-4 py-2.5 rounded-xl text-[12px] font-medium border animate-fade-up-in ${
            msg.type === 'ok'
              ? 'bg-success-soft border-success/20 text-green-700'
              : 'bg-error-soft border-red-200 text-red-600'
          }`}
        >
          {msg.text}
        </div>
      )}

      {/* The scheduler is a promise to the user — so it says exactly what it can
          and can't do, rather than implying cron-grade reliability. */}
      {scheduler && (
        <div className="flex items-start gap-2.5 mb-4 px-4 py-3 rounded-xl bg-surface-2 border border-border shadow-sm">
          <span
            className={`w-[7px] h-[7px] rounded-full mt-1.5 shrink-0 ${
              scheduler.running ? 'bg-green-500' : 'bg-cream-dark'
            }`}
          />
          <p className="text-[11px] text-ink-60 leading-relaxed">
            {scheduler.running ? (
              <>
                <span className="font-semibold text-ink">Scheduler on</span> — checking every{' '}
                {scheduler.tick_seconds}s. {scheduled > 0 ? `${scheduled} agent${scheduled === 1 ? '' : 's'} armed. ` : ''}
                Schedules only fire while Claw is running: a slot that passes while your Mac is
                asleep {scheduler.catchup ? 'runs late and is marked late' : 'is recorded as missed'} — never dropped in silence.
              </>
            ) : (
              <>
                <span className="font-semibold text-ink">Scheduler off</span> — saved agents still
                run when you hit Run now, but nothing fires on its own.
              </>
            )}
          </p>
        </div>
      )}

      {offline && (
        <div className="px-5 py-4 rounded-2xl bg-surface-2 border border-border shadow-sm mb-3">
          <p className="text-[13px] font-semibold text-ink">Claw Core isn't running</p>
          <p className="text-[12px] text-ink-60 mt-1 leading-relaxed">
            Your agents live in the core. Start it and this page fills itself in.
          </p>
        </div>
      )}

      {/* ─── Create / edit form ─── */}
      {draft && (
        <div className="bg-surface-2 border border-border rounded-2xl overflow-hidden mb-4 shadow-sm animate-fade-up-in">
          <div className="px-5 py-3.5 border-b border-border flex items-center justify-between">
            <p className="text-[13px] font-semibold text-ink">
              {draft.id ? 'Edit agent' : 'New agent'}
            </p>
            <button
              onClick={() => setDraft(null)}
              className="text-[16px] leading-none text-ink-35 hover:text-ink px-1"
              aria-label="Cancel"
            >
              ×
            </button>
          </div>
          <div className="px-5 py-4 flex flex-col gap-3.5">
            <Field label="Name">
              <input
                value={draft.name}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                placeholder="Market Brief"
                className="w-full bg-cream-mid border border-border-md rounded-[10px] px-3.5 py-2 text-[12px] text-ink outline-none focus:border-ink/30 transition-colors"
              />
            </Field>

            <Field label="What it does" hint="One line — shown on the card.">
              <input
                value={draft.description}
                onChange={(e) => setDraft({ ...draft, description: e.target.value })}
                placeholder="Briefs me on overnight market moves"
                className="w-full bg-cream-mid border border-border-md rounded-[10px] px-3.5 py-2 text-[12px] text-ink outline-none focus:border-ink/30 transition-colors"
              />
            </Field>

            <Field
              label="Schedule"
              hint="Plain language or cron. Leave empty for manual-only."
            >
              <input
                value={draft.schedule}
                onChange={(e) => setDraft({ ...draft, schedule: e.target.value })}
                placeholder="every day at 9am"
                className="w-full bg-cream-mid border border-border-md rounded-[10px] px-3.5 py-2 text-[12px] text-ink outline-none focus:border-ink/30 transition-colors"
              />
              <div className="flex flex-wrap gap-1.5 mt-2">
                {['every day at 9am', 'every weekday at 8:30', 'every hour', 'every 15 minutes'].map((s) => (
                  <button
                    key={s}
                    onClick={() => setDraft({ ...draft, schedule: s })}
                    className="px-2.5 py-1 rounded-full border border-border text-[10px] font-medium text-ink-60 hover:bg-cream-mid hover:border-border-md transition-all"
                  >
                    {s}
                  </button>
                ))}
              </div>
            </Field>

            <Field
              label="Prompt"
              hint="What the agent is actually run with. It has web search and can read files."
            >
              <textarea
                value={draft.prompt}
                onChange={(e) => setDraft({ ...draft, prompt: e.target.value })}
                rows={6}
                placeholder={
                  'Check the overnight moves in the S&P, Nasdaq and BTC, plus anything that moved them.\n' +
                  'Report in 4 sentences, speech-friendly, no markdown.\n' +
                  "End with a line starting 'SUMMARY:' holding the one-sentence takeaway."
                }
                className="w-full bg-cream-mid border border-border-md rounded-[10px] px-3.5 py-2.5 text-[12px] text-ink outline-none focus:border-ink/30 transition-colors resize-y leading-relaxed"
              />
            </Field>

            <div className="flex items-center gap-2 pt-0.5">
              <button
                onClick={handleSave}
                disabled={!draft.name.trim() || !draft.prompt.trim() || saving}
                className="px-4 py-2 rounded-[10px] text-[12px] font-semibold bg-accent text-white shadow-sm disabled:opacity-40 disabled:cursor-not-allowed hover:opacity-90 transition-opacity"
              >
                {saving ? 'Saving…' : draft.id ? 'Save changes' : 'Save agent'}
              </button>
              {!draft.id && (
                <button
                  onClick={handleAuthor}
                  disabled={authoring}
                  title="Claw writes the prompt and the schedule from your description"
                  className="px-4 py-2 rounded-[10px] text-[12px] font-semibold border border-border text-ink-60 hover:bg-cream-mid hover:border-border-md transition-all disabled:opacity-40"
                >
                  {authoring ? 'Writing…' : '✦ Let Claw write it'}
                </button>
              )}
              <button
                onClick={() => setDraft(null)}
                className="ml-auto text-[12px] font-medium text-ink-35 hover:text-ink transition-colors px-2 py-1"
              >
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ─── The library ─── */}
      {loaded && !offline && agents.length === 0 && !draft && (
        <div className="px-5 py-8 rounded-2xl bg-surface-2 border border-border shadow-sm text-center">
          <p className="text-[13px] font-semibold text-ink">No saved agents yet</p>
          <p className="text-[12px] text-ink-60 mt-1.5 leading-relaxed max-w-xs mx-auto">
            Hit <span className="font-semibold text-ink">New agent</span> — or just say{' '}
            <span className="italic">"Claw, save an agent that briefs me on the market every morning at 9."</span>
          </p>
        </div>
      )}

      <div className="flex flex-col gap-2.5">
        {agents.map((a) => (
          <div
            key={a.id}
            className="bg-surface-2 border border-border rounded-2xl overflow-hidden shadow-sm"
          >
            <div className="px-5 py-4">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <p className={`text-[13px] font-semibold truncate ${a.enabled ? 'text-ink' : 'text-ink-35'}`}>
                      {a.name}
                    </p>
                    {a.running && (
                      <span className="flex items-center gap-1 text-[10px] font-bold uppercase tracking-wider text-gold shrink-0">
                        <span className="w-[5px] h-[5px] rounded-full bg-gold animate-dot-pulse-white" />
                        Running
                      </span>
                    )}
                  </div>
                  {a.description && (
                    <p className="text-[12px] text-ink-60 leading-relaxed mt-1">{a.description}</p>
                  )}
                </div>
                <Toggle
                  checked={a.enabled}
                  disabled={busy === a.id}
                  onChange={() => handleToggle(a)}
                />
              </div>

              {/* schedule + last run */}
              <div className="flex flex-wrap items-center gap-1.5 mt-3">
                <Chip icon={<ClockIcon />}>
                  {a.schedule
                    ? a.enabled
                      ? `${a.schedule_human || a.schedule}${a.next_run ? ` · next ${fmtNext(a.next_run)}` : ''}`
                      : `${a.schedule_human || a.schedule} · paused`
                    : 'Manual only'}
                </Chip>
                {a.last_run && (
                  <Chip
                    tone={a.last_status === 'missed' ? 'warn' : a.last_ok ? 'ok' : 'err'}
                    icon={a.last_status === 'missed' ? <WarnIcon /> : a.last_ok ? <CheckIcon /> : <WarnIcon />}
                  >
                    {a.last_status === 'missed'
                      ? 'Missed a run'
                      : `${a.last_ok ? 'Ran' : 'Failed'} ${fmtAgo(a.last_run)}`}
                  </Chip>
                )}
                {a.runs > 0 && (
                  <button
                    onClick={() => toggleHistory(a)}
                    className="px-2.5 py-1 rounded-full border border-border text-[10px] font-semibold text-ink-60 hover:bg-cream-mid hover:border-border-md transition-all"
                  >
                    {expanded === a.id ? 'Hide history' : `History (${a.runs})`}
                  </button>
                )}
              </div>

              {a.last_result && a.last_status !== 'missed' && (
                <p className="text-[11px] text-ink-60 leading-relaxed mt-2.5 pl-2.5 border-l-2 border-border">
                  {a.last_result}
                </p>
              )}

              <div className="flex items-center gap-2 mt-3.5">
                <button
                  onClick={() => handleRun(a)}
                  disabled={busy === a.id || a.running}
                  className="px-3 py-1.5 rounded-full bg-accent text-white text-[11px] font-semibold hover:opacity-90 transition-opacity disabled:opacity-40 disabled:cursor-not-allowed"
                >
                  {a.running ? 'Running…' : 'Run now'}
                </button>
                <button
                  onClick={() => handleEdit(a)}
                  className="px-3 py-1.5 rounded-full border border-border text-[11px] font-semibold text-ink-60 hover:bg-cream-mid hover:border-border-md transition-all"
                >
                  Edit
                </button>
                <button
                  onClick={() => handleDelete(a)}
                  disabled={busy === a.id}
                  className="ml-auto text-[11px] font-medium text-ink-35 hover:text-red-500 transition-colors px-2 py-1 disabled:opacity-40"
                >
                  Delete
                </button>
              </div>
            </div>

            {/* run history — what this agent has actually been doing */}
            {expanded === a.id && (
              <div className="border-t border-border bg-cream-mid/40 px-5 py-3.5 animate-fade-up-in">
                {(history[a.id] || []).length === 0 ? (
                  <p className="text-[11px] text-ink-35">No runs recorded yet.</p>
                ) : (
                  <div className="flex flex-col gap-2.5">
                    {(history[a.id] || []).map((r, i) => (
                      <div key={r.job_id || i} className="flex items-start gap-2.5">
                        <span
                          className={`w-[6px] h-[6px] rounded-full mt-[5px] shrink-0 ${
                            r.status === 'missed'
                              ? 'bg-warm'
                              : r.ok
                                ? 'bg-green-500'
                                : 'bg-red-400'
                          }`}
                        />
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="text-[11px] font-semibold text-ink">
                              {r.finished ? fmtWhen(r.finished) : '—'}
                            </span>
                            <span className="text-[10px] font-medium text-ink-35 uppercase tracking-wider">
                              {r.trigger === 'catchup' ? 'late' : r.trigger}
                            </span>
                            {typeof r.late_by === 'number' && r.late_by > 0 && (
                              <span className="text-[10px] font-semibold text-warm">
                                ran {fmtDur(r.late_by)} late
                              </span>
                            )}
                            {r.started && r.finished && r.status !== 'missed' && (
                              <span className="text-[10px] text-ink-35 tabular-nums">
                                {fmtDur(r.finished - r.started)}
                              </span>
                            )}
                          </div>
                          <p className="text-[11px] text-ink-60 leading-relaxed mt-0.5">
                            {r.summary}
                          </p>
                          {r.note_path && (
                            <p className="text-[10px] text-ink-35 font-mono truncate mt-0.5">
                              {r.note_path.split('/').slice(-1)[0]}
                            </p>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  )
}

/* ─── Sub-components ─── */

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="flex items-baseline justify-between mb-1.5">
        <label className="text-[11px] font-semibold text-ink">{label}</label>
        {hint && <span className="text-[10px] text-ink-35">{hint}</span>}
      </div>
      {children}
    </div>
  )
}

function Chip({
  children,
  icon,
  tone = 'neutral',
}: {
  children: React.ReactNode
  icon?: React.ReactNode
  tone?: 'neutral' | 'ok' | 'err' | 'warn'
}) {
  const tones = {
    neutral: 'bg-cream-mid border-border text-ink-60',
    ok: 'bg-success-soft border-success/20 text-green-700',
    err: 'bg-error-soft border-red-200 text-red-500',
    warn: 'bg-warm-soft border-warm/25 text-warm',
  }
  return (
    <span
      className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border text-[10px] font-medium ${tones[tone]}`}
    >
      {icon}
      {children}
    </span>
  )
}

function Toggle({
  checked,
  onChange,
  disabled,
}: {
  checked: boolean
  onChange: (val: boolean) => void
  disabled?: boolean
}) {
  return (
    <button
      onClick={() => onChange(!checked)}
      disabled={disabled}
      aria-label={checked ? 'Disable agent' : 'Enable agent'}
      className={`w-[38px] h-[22px] rounded-full transition-all duration-200 relative shrink-0 disabled:opacity-40 ${
        checked ? 'bg-accent' : 'bg-white/[0.12]'
      }`}
    >
      <div
        className={`w-[18px] h-[18px] rounded-full bg-white shadow-[0_1px_3px_rgba(0,0,0,0.18)] absolute top-[2px] transition-transform duration-200 ${
          checked ? 'translate-x-[18px]' : 'translate-x-[2px]'
        }`}
      />
    </button>
  )
}

/* ─── Formatting ─── */

/** Epoch seconds -> "in 4m" / "9:00 AM" / "Tue 9:00 AM". */
function fmtNext(ts: number): string {
  const d = new Date(ts * 1000)
  const mins = Math.round((ts * 1000 - Date.now()) / 60000)
  if (mins <= 0) return 'due now'
  if (mins < 60) return `in ${mins}m`
  const today = new Date().toDateString() === d.toDateString()
  const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
  return today ? time : `${d.toLocaleDateString([], { weekday: 'short' })} ${time}`
}

/** Epoch seconds -> "2m ago" / "yesterday". */
function fmtAgo(ts: number): string {
  const s = Math.max(0, Date.now() / 1000 - ts)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)}m ago`
  if (s < 86400) return `${Math.round(s / 3600)}h ago`
  const d = Math.round(s / 86400)
  return d === 1 ? 'yesterday' : `${d}d ago`
}

/** Epoch seconds -> "Jul 12, 9:00 AM". */
function fmtWhen(ts: number): string {
  return new Date(ts * 1000).toLocaleString([], {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  })
}

/** Seconds -> "45s" / "3m" / "2h 10m". */
function fmtDur(s: number): string {
  if (s < 60) return `${Math.round(s)}s`
  if (s < 3600) return `${Math.round(s / 60)}m`
  const h = Math.floor(s / 3600)
  const m = Math.round((s % 3600) / 60)
  return m ? `${h}h ${m}m` : `${h}h`
}

/* ─── Icons ─── */

function ClockIcon() {
  return (
    <svg width="10" height="10" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="8" cy="8" r="6" />
      <polyline points="8,5 8,8 10,10" />
    </svg>
  )
}

function CheckIcon() {
  return (
    <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round">
      <polyline points="20 6 9 17 4 12" />
    </svg>
  )
}

function WarnIcon() {
  return (
    <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="10" />
      <line x1="12" y1="7" x2="12" y2="13" />
      <line x1="12" y1="17" x2="12.01" y2="17" />
    </svg>
  )
}
