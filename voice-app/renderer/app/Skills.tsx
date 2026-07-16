import { useState, useEffect, useCallback } from 'react'

/**
 * Skills Library — the browsable gallery over ~/.claw/skills/*.md (core/skills.py).
 *
 * A skill is a markdown file whose BODY is injected into Claw's system prompt while
 * it's active, so the Activate toggle here is not decoration: it changes real
 * replies and rides into background agent jobs too.
 *
 * Everything talks to Claw Core over loopback (same as Companion.tsx) — the core is
 * the single source of truth for what a skill is and whether it's on.
 */
const BRAIN = 'http://127.0.0.1:8848'

const ALL = 'All'

interface Skill {
  id: string
  name: string
  author: string
  category: string
  triggers: string[]
  description: string
  bullets: string[]
  always_on: boolean
  active: boolean
  chars: number
  path: string
  body?: string
}

type Draft = {
  name: string
  category: string
  description: string
  triggers: string
  bullets: string
  body: string
}

const EMPTY_DRAFT: Draft = {
  name: '', category: 'General', description: '', triggers: '', bullets: '', body: '',
}

export default function Skills() {
  const [skills, setSkills] = useState<Skill[]>([])
  const [categories, setCategories] = useState<string[]>([])
  const [filter, setFilter] = useState<string>(ALL)
  const [selected, setSelected] = useState<Skill | null>(null)
  const [loading, setLoading] = useState(true)
  const [offline, setOffline] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)

  // create / edit sheet
  const [sheet, setSheet] = useState<'none' | 'create' | 'edit'>('none')
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT)
  const [wish, setWish] = useState('')          // "let Claw write it" request
  const [authoring, setAuthoring] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  const load = useCallback(async (keepId?: string) => {
    try {
      const res = await fetch(`${BRAIN}/skills`)
      const data = await res.json()
      const list: Skill[] = data.skills || []
      setSkills(list)
      setCategories(data.categories || [])
      setOffline(false)
      setSelected((prev) => {
        const want = keepId ?? prev?.id
        return list.find((s) => s.id === want) ?? prev ?? null
      })
    } catch {
      setOffline(true)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  async function toggle(s: Skill) {
    if (s.always_on || busy) return
    setBusy(s.id)
    const verb = s.active ? 'deactivate' : 'activate'
    // optimistic — the toggle must feel instant even though it hits the core
    setSkills((prev) => prev.map((x) => (x.id === s.id ? { ...x, active: !x.active } : x)))
    try {
      await fetch(`${BRAIN}/skills/${s.id}/${verb}`, { method: 'POST' })
      await load(s.id)
    } catch {
      await load(s.id)                          // failed — snap back to the truth
    } finally {
      setBusy(null)
    }
  }

  async function openEdit(s: Skill) {
    setErr(null)
    try {
      const full: Skill = await (await fetch(`${BRAIN}/skills/${s.id}`)).json()
      setDraft({
        name: full.name,
        category: full.category,
        description: full.description,
        triggers: (full.triggers || []).join(', '),
        bullets: (full.bullets || []).join('\n'),
        body: full.body || '',
      })
      setSheet('edit')
    } catch {
      setErr('Could not load that skill.')
    }
  }

  function payload(d: Draft) {
    return {
      name: d.name.trim(),
      category: d.category,
      description: d.description.trim(),
      author: 'Abhijeeth',
      triggers: d.triggers.split(',').map((t) => t.trim()).filter(Boolean),
      bullets: d.bullets.split('\n').map((b) => b.trim()).filter(Boolean),
      body: d.body.trim(),
    }
  }

  async function save() {
    const p = payload(draft)
    if (!p.name || !p.body) { setErr('A skill needs a name and a body.'); return }
    setErr(null)
    setBusy('save')
    try {
      const editing = sheet === 'edit' && selected
      const res = editing
        ? await fetch(`${BRAIN}/skills/${selected!.id}`, {
            method: 'PUT',
            headers: { 'content-type': 'application/json' },
            body: JSON.stringify(p),
          })
        : await fetch(`${BRAIN}/skills`, {
            method: 'POST',
            headers: { 'content-type': 'application/json' },
            body: JSON.stringify({ ...p, activate: true }),
          })
      const data = await res.json()
      if (!res.ok) { setErr(data.error || 'Could not save that skill.'); return }
      setSheet('none')
      setDraft(EMPTY_DRAFT)
      setWish('')
      await load(data.id)
    } catch {
      setErr('Claw Core is not responding.')
    } finally {
      setBusy(null)
    }
  }

  /** "Let Claw write it" — the core drafts the whole skill from one sentence. */
  async function authorIt() {
    const request = wish.trim()
    if (!request || authoring) return
    setAuthoring(true)
    setErr(null)
    try {
      const res = await fetch(`${BRAIN}/skills/author`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ request, author: 'Abhijeeth', activate: false }),
      })
      const data = await res.json()
      if (!res.ok) { setErr(data.error || 'Claw could not write that one.'); return }
      // it wrote a real file; pull it into the form so he can edit before keeping it
      setDraft({
        name: data.name,
        category: data.category,
        description: data.description,
        triggers: (data.triggers || []).join(', '),
        bullets: (data.bullets || []).join('\n'),
        body: data.body || '',
      })
      setSelected(data)
      setSheet('edit')
      await load(data.id)
    } catch {
      setErr('Claw Core is not responding.')
    } finally {
      setAuthoring(false)
    }
  }

  async function remove(s: Skill) {
    if (s.always_on || busy) return
    if (!confirm(`Delete "${s.name}"? The .md file is removed from ~/.claw/skills.`)) return
    setBusy(s.id)
    try {
      const res = await fetch(`${BRAIN}/skills/${s.id}`, { method: 'DELETE' })
      if (res.ok) { setSelected(null); setSheet('none') }
      await load()
    } catch {
      setErr('Claw Core is not responding.')
    } finally {
      setBusy(null)
    }
  }

  const shown = filter === ALL ? skills : skills.filter((s) => s.category === filter)
  const activeCount = skills.filter((s) => s.active).length

  return (
    <div className="max-w-2xl pb-12">
      <div className="flex items-start justify-between mb-6">
        <div>
          <h2 className="font-display text-[22px] font-bold text-ink tracking-tight mb-1">Skills</h2>
          <p className="text-[13px] text-ink-35">
            Switch a skill on and it rides into every reply — and every background agent.
          </p>
        </div>
        <button
          onClick={() => { setErr(null); setDraft(EMPTY_DRAFT); setWish(''); setSelected(null); setSheet('create') }}
          className="titlebar-no-drag shrink-0 px-4 py-2 rounded-full bg-accent text-white text-[12px] font-semibold hover:opacity-90 transition-opacity"
        >
          Create a skill
        </button>
      </div>

      {offline && (
        <div className="mb-4 px-4 py-3 rounded-2xl bg-warm-soft border border-border text-[12px] text-ink-60">
          Claw Core isn’t running — start it and this gallery will fill up.
        </div>
      )}

      {/* Active summary */}
      {!loading && !offline && (
        <div className="bg-dark rounded-[20px] mb-4 px-5 py-4 shadow-lg relative overflow-hidden">
          <div className="absolute inset-0 bg-[radial-gradient(circle_at_85%_15%,rgba(255,255,255,0.04)_0%,transparent_50%)] pointer-events-none" />
          <div className="relative flex items-center justify-between">
            <div>
              <p className="text-[9px] font-bold tracking-[0.12em] uppercase text-white/28 mb-1">Active now</p>
              <p className="text-[13px] text-white/85 font-medium">
                {activeCount} of {skills.length} skills are shaping Claw’s answers.
              </p>
            </div>
            <span className="text-[28px] font-extrabold text-white/90 tabular-nums leading-none">{activeCount}</span>
          </div>
        </div>
      )}

      {/* Category filters */}
      <div className="flex flex-wrap gap-1.5 mb-4">
        {[ALL, ...categories].map((c) => {
          const n = c === ALL ? skills.length : skills.filter((s) => s.category === c).length
          return (
            <button
              key={c}
              onClick={() => setFilter(c)}
              className={`px-3 py-1.5 rounded-full text-[12px] font-semibold transition-all duration-150 border ${
                filter === c
                  ? 'bg-dark text-white border-ink shadow-sm'
                  : 'bg-surface-2 text-ink-60 border-border hover:border-border-md hover:text-ink'
              }`}
            >
              {c}
              <span className={`ml-1.5 tabular-nums ${filter === c ? 'text-white/45' : 'text-ink-35'}`}>{n}</span>
            </button>
          )
        })}
      </div>

      {/* Card grid */}
      {loading ? (
        <p className="text-[12px] text-ink-35">Loading…</p>
      ) : (
        <div className="grid grid-cols-2 gap-2.5">
          {shown.map((s) => (
            <button
              key={s.id}
              onClick={() => setSelected(s)}
              className={`text-left bg-surface-2 border rounded-2xl p-4 shadow-sm transition-all duration-150 hover:shadow-md ${
                selected?.id === s.id ? 'border-ink/30' : 'border-border hover:border-border-md'
              }`}
            >
              <div className="flex items-start justify-between gap-2 mb-1.5">
                <p className="text-[13px] font-bold text-ink leading-tight">{s.name}</p>
                {s.active && (
                  <span className="shrink-0 w-[7px] h-[7px] rounded-full bg-success mt-1" title="Active" />
                )}
              </div>
              <p className="text-[11px] text-ink-60 leading-relaxed line-clamp-2 mb-3">{s.description}</p>
              <div className="flex items-center justify-between">
                <span className="text-[9px] font-bold uppercase tracking-[0.1em] text-ink-35">{s.category}</span>
                <span className="text-[10px] text-ink-35">{s.always_on ? 'Always on' : s.active ? 'On' : 'Off'}</span>
              </div>
            </button>
          ))}
          {shown.length === 0 && (
            <p className="text-[12px] text-ink-35 col-span-2">Nothing in {filter} yet.</p>
          )}
        </div>
      )}

      {/* Detail pane */}
      {selected && sheet === 'none' && (
        <div className="mt-4 bg-surface-2 border border-border rounded-2xl overflow-hidden shadow-sm animate-fade-up-in">
          <div className="px-5 py-4 border-b border-border flex items-start justify-between gap-4">
            <div className="min-w-0">
              <p className="text-[15px] font-bold text-ink">{selected.name}</p>
              <p className="text-[11px] text-ink-35 mt-0.5">
                {selected.category} · by {selected.author} · {selected.chars} chars
              </p>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              {selected.always_on ? (
                <span className="text-[10px] font-bold uppercase tracking-wider text-success">Always on</span>
              ) : (
                <Toggle checked={selected.active} onChange={() => toggle(selected)} />
              )}
            </div>
          </div>

          <div className="px-5 py-4">
            <p className="text-[12px] text-ink-60 leading-relaxed mb-4">{selected.description}</p>

            {selected.bullets.length > 0 && (
              <>
                <p className="text-[9px] font-bold text-ink-35 uppercase tracking-[0.11em] mb-2">Inside this skill</p>
                <ul className="flex flex-col gap-1.5 mb-4">
                  {selected.bullets.map((b, i) => (
                    <li key={i} className="flex items-start gap-2 text-[12px] text-ink leading-relaxed">
                      <span className="text-[8px] text-gold mt-1.5">✦</span>
                      <span>{b}</span>
                    </li>
                  ))}
                </ul>
              </>
            )}

            {selected.triggers.length > 0 && (
              <>
                <p className="text-[9px] font-bold text-ink-35 uppercase tracking-[0.11em] mb-2">Arms itself when you say</p>
                <div className="flex flex-wrap gap-1.5 mb-4">
                  {selected.triggers.map((t) => (
                    <span key={t} className="px-2.5 py-1 rounded-full bg-cream-mid border border-border text-[11px] text-ink-60">
                      {t}
                    </span>
                  ))}
                </div>
              </>
            )}

            <div className="flex items-center gap-2 pt-1">
              {!selected.always_on && (
                <button
                  onClick={() => toggle(selected)}
                  disabled={busy === selected.id}
                  className={`px-4 py-2 rounded-full text-[12px] font-semibold transition-opacity disabled:opacity-40 ${
                    selected.active
                      ? 'border border-border text-ink-60 hover:bg-cream-mid hover:border-border-md'
                      : 'bg-accent text-white hover:opacity-90'
                  }`}
                >
                  {selected.active ? 'Deactivate' : 'Activate Skill'}
                </button>
              )}
              <button
                onClick={() => openEdit(selected)}
                className="px-4 py-2 rounded-full border border-border text-[12px] font-semibold text-ink-60 hover:bg-cream-mid hover:border-border-md transition-all"
              >
                Edit
              </button>
              {!selected.always_on && (
                <button
                  onClick={() => remove(selected)}
                  disabled={busy === selected.id}
                  className="ml-auto text-[12px] font-medium text-ink-35 hover:text-red-500 transition-colors px-2 py-1 disabled:opacity-40"
                >
                  Delete
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Create / edit sheet */}
      {sheet !== 'none' && (
        <div className="mt-4 bg-surface-2 border border-border rounded-2xl overflow-hidden shadow-sm animate-fade-up-in">
          <div className="px-5 py-4 border-b border-border flex items-center justify-between">
            <p className="text-[15px] font-bold text-ink">
              {sheet === 'edit' ? `Edit ${draft.name || 'skill'}` : 'Create a skill'}
            </p>
            <button
              onClick={() => { setSheet('none'); setErr(null) }}
              className="text-[16px] leading-none text-ink-35 hover:text-ink px-1"
              aria-label="Close"
            >
              ×
            </button>
          </div>

          <div className="px-5 py-4 flex flex-col gap-3">
            {sheet === 'create' && (
              <div className="p-3.5 rounded-xl bg-cream-mid border border-border">
                <p className="text-[11px] font-bold text-ink mb-2 flex items-center gap-1.5">
                  <span className="text-[8px] text-gold">✦</span> Let Claw write it
                </p>
                <div className="flex items-center gap-2">
                  <input
                    value={wish}
                    onChange={(e) => setWish(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') authorIt() }}
                    placeholder="a skill that checks my backtests for lookahead bias"
                    className="flex-1 bg-surface-2 border border-border-md rounded-[10px] px-3.5 py-2 text-[12px] text-ink outline-none focus:border-ink/30 transition-colors"
                  />
                  <button
                    onClick={authorIt}
                    disabled={!wish.trim() || authoring}
                    className="px-4 py-2 rounded-[10px] text-[12px] font-semibold bg-accent text-white disabled:opacity-40 hover:opacity-90 transition-opacity whitespace-nowrap"
                  >
                    {authoring ? 'Writing…' : 'Draft it'}
                  </button>
                </div>
                <p className="text-[10px] text-ink-35 mt-2">
                  Claw drafts the whole pack, then drops it here for you to edit. You can also just say it out loud: “Claw, make a skill that…”
                </p>
              </div>
            )}

            <Field label="Name">
              <input
                value={draft.name}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                placeholder="Trading Research"
                className="w-full bg-cream-mid border border-border-md rounded-[10px] px-3.5 py-2 text-[12px] text-ink outline-none focus:border-ink/30 transition-colors"
              />
            </Field>

            <Field label="Category">
              <div className="flex flex-wrap gap-1.5">
                {(categories.length ? categories : ['General']).map((c) => (
                  <button
                    key={c}
                    onClick={() => setDraft({ ...draft, category: c })}
                    className={`px-3 py-1.5 rounded-full text-[11px] font-semibold border transition-all ${
                      draft.category === c
                        ? 'bg-dark text-white border-ink'
                        : 'bg-cream-mid text-ink-60 border-border hover:border-border-md'
                    }`}
                  >
                    {c}
                  </button>
                ))}
              </div>
            </Field>

            <Field label="Description" hint="One line, shown on the card.">
              <input
                value={draft.description}
                onChange={(e) => setDraft({ ...draft, description: e.target.value })}
                className="w-full bg-cream-mid border border-border-md rounded-[10px] px-3.5 py-2 text-[12px] text-ink outline-none focus:border-ink/30 transition-colors"
              />
            </Field>

            <Field label="Triggers" hint="Comma-separated. Saying one of these arms the skill for that question.">
              <input
                value={draft.triggers}
                onChange={(e) => setDraft({ ...draft, triggers: e.target.value })}
                placeholder="backtest, sharpe, drawdown"
                className="w-full bg-cream-mid border border-border-md rounded-[10px] px-3.5 py-2 text-[12px] text-ink outline-none focus:border-ink/30 transition-colors"
              />
            </Field>

            <Field label="Inside this skill" hint="One bullet per line.">
              <textarea
                value={draft.bullets}
                onChange={(e) => setDraft({ ...draft, bullets: e.target.value })}
                rows={3}
                className="w-full bg-cream-mid border border-border-md rounded-[10px] px-3.5 py-2 text-[12px] text-ink outline-none focus:border-ink/30 transition-colors resize-none"
              />
            </Field>

            <Field label="Instructions" hint="This IS the skill — it goes straight into Claw's system prompt.">
              <textarea
                value={draft.body}
                onChange={(e) => setDraft({ ...draft, body: e.target.value })}
                rows={8}
                placeholder="When the user asks about a backtest, always check for lookahead bias before discussing the result…"
                className="w-full bg-cream-mid border border-border-md rounded-[10px] px-3.5 py-2 text-[12px] font-mono text-ink outline-none focus:border-ink/30 transition-colors resize-none leading-relaxed"
              />
            </Field>

            {err && <p className="text-[11px] font-medium text-red-500">{err}</p>}

            <div className="flex items-center gap-2 pt-1">
              <button
                onClick={save}
                disabled={busy === 'save'}
                className="px-4 py-2 rounded-full bg-accent text-white text-[12px] font-semibold hover:opacity-90 transition-opacity disabled:opacity-40"
              >
                {busy === 'save' ? 'Saving…' : sheet === 'edit' ? 'Save changes' : 'Save & activate'}
              </button>
              <button
                onClick={() => { setSheet('none'); setErr(null) }}
                className="px-4 py-2 rounded-full border border-border text-[12px] font-semibold text-ink-60 hover:bg-cream-mid hover:border-border-md transition-all"
              >
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

/* ─── Sub-components ─── */

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div>
      <p className="text-[11px] font-semibold text-ink mb-1.5">
        {label}
        {hint && <span className="ml-2 font-normal text-[10px] text-ink-35">{hint}</span>}
      </p>
      {children}
    </div>
  )
}

function Toggle({ checked, onChange }: { checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <button
      onClick={() => onChange(!checked)}
      className={`w-[38px] h-[22px] rounded-full transition-all duration-200 relative shrink-0 ${
        checked ? 'bg-dark' : 'bg-cream-dark'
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
