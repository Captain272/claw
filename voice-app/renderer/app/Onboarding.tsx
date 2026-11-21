import { useCallback, useEffect, useRef, useState } from 'react'
import PuppyFigure from '../buddy/PuppyFigure'
import type { PermissionsStatus } from '../shared/types'

// Onboarding — the HeyClicky-grade 5-step flow (REVAMP §2.2) + a final screen
// that teaches the two interactions. One permission per screen, one-line
// reason, LIVE verification: the renderer polls 'permissions:status' every
// second so Continue enables the moment macOS grants access — no "did it
// work?" doubt. Every permission screen has a skip with its one-line
// consequence, so nobody is ever trapped.

interface OnboardingProps {
  onComplete: () => void
}

const POLL_MS = 1_000
const BRAIN_HINT_AFTER_MS = 60_000

const TOTAL_STEPS = 7 // welcome, mic, screen, accessibility, vault, brain, ready

export default function Onboarding({ onComplete }: OnboardingProps) {
  const [step, setStep] = useState(0)
  const [perms, setPerms] = useState<PermissionsStatus>({
    mic: 'unknown',
    screen: 'unknown',
    accessibility: false
  })

  // ─── Live permission polling (drives every Continue button) ───
  const refreshPerms = useCallback(async () => {
    try {
      setPerms(await window.electronAPI.permissions.status())
    } catch { /* preload not ready — next tick */ }
  }, [])

  useEffect(() => {
    refreshPerms()
    const t = setInterval(refreshPerms, POLL_MS)
    return () => clearInterval(t)
  }, [refreshPerms])

  const micGranted = perms.mic === 'granted'
  const screenGranted = perms.screen === 'granted'
  const a11yGranted = perms.accessibility

  // ─── Vault picker (step 4) ───
  const [vaultPath, setVaultPath] = useState('')
  const [vaultBusy, setVaultBusy] = useState(false)

  useEffect(() => {
    if (step !== 4) return
    window.electronAPI.getVaultPath().then(setVaultPath).catch(() => {})
  }, [step])

  async function useDefaultVault() {
    setVaultBusy(true)
    try {
      const res = await window.electronAPI.setVaultPath('~/Documents/ClawNotes')
      if (res.ok && res.path) setVaultPath(res.path)
    } finally { setVaultBusy(false) }
  }

  async function pickVaultFolder() {
    setVaultBusy(true)
    try {
      const res = await window.electronAPI.pickVaultFolder()
      if (res.ok && res.path) setVaultPath(res.path)
    } finally { setVaultBusy(false) }
  }

  async function confirmVault() {
    setVaultBusy(true)
    try {
      const res = await window.electronAPI.setVaultPath(vaultPath)
      if (res.ok && res.path) setVaultPath(res.path)
      next()
    } finally { setVaultBusy(false) }
  }

  // ─── Brain check (step 5): poll Claw Core /health every second ───
  const [brainReady, setBrainReady] = useState(false)
  const [brainWaitedMs, setBrainWaitedMs] = useState(0)
  const [claudeCli, setClaudeCli] = useState<boolean | null>(null)
  const [llamaServer, setLlamaServer] = useState(false)
  const brainTimer = useRef<ReturnType<typeof setInterval> | null>(null)

  useEffect(() => {
    if (step !== 5) return
    window.electronAPI.brainInfo().then((info) => {
      setClaudeCli(info.claudeCli)
      setLlamaServer(info.llamaServer)
    }).catch(() => {})
  }, [step])

  useEffect(() => {
    if (step !== 5 || brainReady) {
      if (brainTimer.current) { clearInterval(brainTimer.current); brainTimer.current = null }
      return
    }
    let waited = 0
    const tick = async () => {
      try {
        if (await window.electronAPI.clawHealthCheck()) {
          setBrainReady(true)
          return
        }
      } catch { /* main not ready — keep polling */ }
      waited += POLL_MS
      setBrainWaitedMs(waited)
    }
    tick()
    brainTimer.current = setInterval(tick, POLL_MS)
    return () => {
      if (brainTimer.current) { clearInterval(brainTimer.current); brainTimer.current = null }
    }
  }, [step, brainReady])

  const next = useCallback(() => {
    setStep((s) => Math.min(s + 1, TOTAL_STEPS - 1))
  }, [])

  function finish() {
    // The real cursor buddy joins the celebration (safe no-op if hidden).
    window.electronAPI?.buddy?.setState('celebrating', 'All set — talk to me anytime!')
    onComplete()
  }

  async function requestMic() {
    try { await window.electronAPI.permissions.request('mic') } catch { /* poll catches it */ }
    refreshPerms()
  }
  async function requestScreen() {
    // Registers Claw with TCC (so it appears in the list), opens System Settings,
    // and shows the floating drag-me chip.
    try { await window.electronAPI.permissions.request('screen') } catch { /* ignore */ }
  }
  async function requestAccessibility() {
    // prompt=true adds Claw to the Accessibility list + opens the pane + drag chip.
    try { await window.electronAPI.permissions.request('accessibility') } catch { /* ignore */ }
    refreshPerms()
  }

  // Dismiss the floating permission chip when leaving those steps.
  useEffect(() => {
    if (step !== 2 && step !== 3) {
      window.electronAPI?.permissionHelper?.dismiss?.()
    }
  }, [step])

  const steps = [
    // ── Step 0 · Welcome ──
    <div key="welcome" className="flex flex-col items-center justify-center text-center animate-fade-up-in">
      <OnboardingPuppy state="celebrating" />
      <h1 className="font-display text-3xl font-extrabold text-ink mb-3 tracking-tight">
        Hey. I&apos;m Claw.
      </h1>
      <p className="text-ink-60 text-[15px] mb-10 max-w-sm leading-relaxed">
        Your voice copilot. Let&apos;s get set up — takes a minute.
      </p>
      <button onClick={next} className="px-10 py-3.5 rounded-full bg-accent text-white font-display font-semibold text-[15px] hover:bg-accent-hover transition-all duration-200 shadow-md hover:shadow-lg hover:scale-[1.02] active:scale-[0.98]">
        Let&apos;s go
      </button>
    </div>,

    // ── Step 1 · Microphone ──
    <PermissionStep
      key="mic"
      icon={<MicGlyph />}
      title="Let me hear you."
      sub="Only while you hold the hotkey or after your wake word."
      granted={micGranted}
      grantedLabel="Microphone access granted"
      actionLabel={perms.mic === 'denied' || perms.mic === 'restricted' ? 'Open System Settings' : 'Grant microphone access'}
      onAction={requestMic}
      hint={perms.mic === 'denied' || perms.mic === 'restricted'
        ? 'Microphone was previously turned off — flip Claw on under Privacy → Microphone and this screen will update by itself.'
        : undefined}
      skipConsequence="Skip for now — Claw won't be able to hear you until you grant it."
      onSkip={next}
      onContinue={next}
    />,

    // ── Step 2 · Screen Recording ──
    <PermissionStep
      key="screen"
      icon={<ScreenGlyph />}
      title="Let me see your screen."
      sub="Only when you ask about it. Nothing is recorded."
      granted={screenGranted}
      grantedLabel="Screen recording granted"
      actionLabel="Open System Settings"
      onAction={requestScreen}
      hint="Claw should appear in the list after you click Open System Settings — flip it on. If it’s missing, drag the floating Claw chip into the list. macOS may ask you to relaunch."
      skipConsequence={'Skip for now — "what’s on my screen?" won’t work.'}
      onSkip={next}
      onContinue={next}
    />,

    // ── Step 3 · Accessibility ──
    <PermissionStep
      key="accessibility"
      icon={<CursorGlyph />}
      title="Let me click and type for you."
      sub={'This is how "click the submit button" works.'}
      granted={a11yGranted}
      grantedLabel="Accessibility access granted"
      actionLabel="Open System Settings"
      onAction={requestAccessibility}
      hint="Find Claw in the Accessibility list and flip it on — or drag the floating Claw chip into the list. You may need to unlock with your password. This screen updates by itself."
      skipConsequence="Skip for now — Claw won't be able to click or type for you."
      onSkip={next}
      onContinue={next}
    />,

    // ── Step 4 · Vault folder ──
    <div key="vault" className="flex flex-col items-center justify-center text-center animate-fade-up-in">
      <div className="w-20 h-20 rounded-2xl bg-ink-07 flex items-center justify-center mb-6 text-ink-35">
        <VaultGlyph />
      </div>
      <h2 className="font-display text-2xl font-extrabold text-ink mb-2 tracking-tight">
        Where should I save notes?
      </h2>
      <p className="text-ink-60 text-[14px] mb-4 max-w-sm leading-relaxed">
        Research, captures, and daily logs land here as Markdown — Obsidian-compatible.
      </p>
      <p className="text-[12px] font-mono text-ink-50 bg-ink-07 px-3 py-2 rounded-lg mb-6 max-w-md truncate w-full">
        {vaultPath || '~/Documents/ClawNotes'}
      </p>
      <div className="flex flex-wrap items-center justify-center gap-3 mb-6">
        <button
          type="button"
          disabled={vaultBusy}
          onClick={useDefaultVault}
          className="px-6 py-3 rounded-full border border-border bg-surface-2 text-ink font-display font-semibold text-[13px] hover:bg-surface transition-colors disabled:opacity-50"
        >
          Use default
        </button>
        <button
          type="button"
          disabled={vaultBusy}
          onClick={pickVaultFolder}
          className="px-6 py-3 rounded-full border border-border bg-surface-2 text-ink font-display font-semibold text-[13px] hover:bg-surface transition-colors disabled:opacity-50"
        >
          Choose folder…
        </button>
      </div>
      <button
        type="button"
        disabled={vaultBusy || !vaultPath}
        onClick={confirmVault}
        className="px-10 py-3.5 rounded-full bg-accent text-white font-display font-semibold text-[14px] hover:bg-accent-hover transition-all duration-200 shadow-sm hover:shadow-md disabled:opacity-50"
      >
        Continue
      </button>
    </div>,

    // ── Step 5 · Brain check ──
    <div key="brain" className="flex flex-col items-center justify-center text-center animate-fade-up-in">
      <OnboardingPuppy state={brainReady ? 'celebrating' : 'thinking'} />
      <h2 className="font-display text-2xl font-extrabold text-ink mb-2 tracking-tight">
        {brainReady ? 'Ready.' : 'Warming up my brain…'}
      </h2>
      <p className="text-ink-60 text-[14px] mb-6 max-w-sm leading-relaxed">
        {brainReady
          ? 'Claw Core is up — I can hear, think, and answer.'
          : 'Starting Claw Core — first boot can take up to a minute while the speech model loads.'}
      </p>

      {claudeCli === false && (
        <div className="px-5 py-3 rounded-xl bg-warm-soft border border-warm/15 mb-4 max-w-[400px] text-left">
          <p className="text-[12px] text-ink-60 leading-relaxed">
            <span className="font-display font-bold text-warm">No Claude CLI found.</span>{' '}
            {llamaServer
              ? 'Claw can fall back to the bundled local model for basic replies — install the '
              : 'Install the '}
            <button type="button" onClick={() => window.electronAPI.openExternal('https://docs.anthropic.com/en/docs/claude-code/quickstart')} className="text-accent underline underline-offset-2">
              Claude Code CLI
            </button>
            {llamaServer
              ? ' for subscription-quality answers, or add API keys in Settings.'
              : ' and sign in — Claw uses your subscription for keyless replies. Or add API keys in Settings.'}
          </p>
        </div>
      )}

      {brainReady ? (
        <button onClick={next} className="px-10 py-3.5 rounded-full bg-accent text-white font-display font-semibold text-[14px] hover:bg-accent-hover transition-all duration-200 shadow-sm hover:shadow-md">
          Continue
        </button>
      ) : (
        <>
          <div className="flex items-center gap-2 mb-6">
            <div className="w-[5px] h-[5px] rounded-full bg-dark/30 animate-dot-bounce" />
            <div className="w-[5px] h-[5px] rounded-full bg-dark/30 animate-dot-bounce" style={{ animationDelay: '0.15s' }} />
            <div className="w-[5px] h-[5px] rounded-full bg-dark/30 animate-dot-bounce" style={{ animationDelay: '0.3s' }} />
          </div>
          {brainWaitedMs >= BRAIN_HINT_AFTER_MS && (
            <div className="px-5 py-3 rounded-xl bg-warm-soft border border-warm/15 mb-6 max-w-[400px] text-left">
              <p className="text-[12px] text-ink-60 leading-relaxed">
                <span className="font-display font-bold text-warm">Still starting?</span>{' '}
                Claw Core isn&apos;t answering yet. Quit and reopen Claw, or check Console.app for
                &ldquo;claw-core&rdquo; / &ldquo;backend&rdquo; logs — this screen flips to Ready
                the moment <code className="px-1 py-0.5 rounded bg-ink-07 font-mono text-[11px]">/health</code> responds.
              </p>
            </div>
          )}
          <button onClick={next} className="text-[13px] text-ink-35 font-medium hover:text-ink-60 transition-colors">
            Continue anyway — I&apos;ll wake it up later
          </button>
        </>
      )}
    </div>,

    // ── Step 6 · Ready: teach the two interactions ──
    <div key="ready" className="flex flex-col items-center justify-center text-center animate-fade-up-in">
      <OnboardingPuppy state="celebrating" />
      <h2 className="font-display text-3xl font-extrabold text-ink mb-3 tracking-tight">You&apos;re all set.</h2>
      <p className="text-ink-60 text-[14px] mb-8 max-w-sm leading-relaxed">
        Two ways to talk to me, anywhere on your Mac.
      </p>
      <div className="flex flex-col gap-3 mb-10 w-full max-w-[400px]">
        <InteractionCard
          keyLabel="⌃⌥D"
          title="Hold-to-talk"
          description="Press the hotkey and just talk — I listen, answer out loud, and keep the conversation going. Press again when you're done."
        />
        <InteractionCard
          keyLabel="“hey claw”"
          title="Wake word"
          description="Say it out loud when wake mode is on and I'll perk up and listen — no keyboard needed."
          wide
        />
      </div>
      <button onClick={finish} className="px-10 py-3.5 rounded-full bg-accent text-white font-display font-semibold text-[15px] hover:bg-accent-hover transition-all duration-200 shadow-md hover:shadow-lg hover:scale-[1.02] active:scale-[0.98]">
        Start talking to Claw
      </button>
    </div>
  ]

  return (
    <div className="h-screen bg-cream flex flex-col">
      {/* Titlebar drag region */}
      <div className="titlebar-drag absolute top-0 left-0 right-0 h-8" />

      {/* Progress bar */}
      <div className="flex gap-1.5 px-10 pt-10">
        {steps.map((_, i) => (
          <div key={i} className="h-[3px] flex-1 rounded-full overflow-hidden bg-ink-07">
            <div className={`h-full rounded-full transition-all duration-500 ease-out ${i <= step ? 'bg-accent w-full' : 'w-0'}`} />
          </div>
        ))}
      </div>

      {/* Step counter */}
      <div className="px-10 mt-4">
        <span className="text-[11px] text-ink-35 font-medium">
          {step + 1} of {steps.length}
        </span>
      </div>

      {/* Content */}
      <div className="flex-1 flex items-center justify-center px-10">
        {steps[step]}
      </div>
    </div>
  )
}

// ─── Pieces ───

/** The real Claw puppy, embedded in-page (same artwork as the cursor buddy —
 *  the styles.css `.buddy--<state>` rules drive the animation). */
function OnboardingPuppy({ state }: { state: 'idle' | 'thinking' | 'celebrating' }) {
  return (
    <div className="mb-6" style={{ width: 92, height: 92 }}>
      <div
        className={`buddy-char buddy--${state}`}
        style={{ position: 'relative', left: 0, bottom: 0, width: 92, height: 92 }}
      >
        <PuppyFigure state={state} />
      </div>
    </div>
  )
}

/** One permission per screen: reason, live-verified Continue, honest skip. */
function PermissionStep({
  icon,
  title,
  sub,
  granted,
  grantedLabel,
  actionLabel,
  onAction,
  hint,
  skipConsequence,
  onSkip,
  onContinue
}: {
  icon: React.ReactNode
  title: string
  sub: string
  granted: boolean
  grantedLabel: string
  actionLabel: string
  onAction: () => void
  hint?: string
  skipConsequence: string
  onSkip: () => void
  onContinue: () => void
}) {
  return (
    <div className="flex flex-col items-center justify-center text-center animate-fade-up-in">
      <div className="w-20 h-20 rounded-2xl bg-ink-07 flex items-center justify-center mb-6 text-ink-35">
        {icon}
      </div>
      <h2 className="font-display text-2xl font-extrabold text-ink mb-2 tracking-tight">{title}</h2>
      <p className="text-ink-60 text-[14px] mb-6 max-w-sm leading-relaxed">{sub}</p>

      {granted ? (
        <div className="flex flex-col items-center gap-4">
          <div className="flex items-center gap-2.5 px-4 py-2.5 rounded-xl bg-success-soft border border-success/15">
            <div className="w-5 h-5 rounded-full bg-success flex items-center justify-center">
              <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="white" strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round">
                <polyline points="20 6 9 17 4 12" />
              </svg>
            </div>
            <span className="text-success font-semibold text-[13px]">{grantedLabel}</span>
          </div>
          <button onClick={onContinue} className="px-10 py-3.5 rounded-full bg-accent text-white font-display font-semibold text-[14px] hover:bg-accent-hover transition-all duration-200 shadow-sm hover:shadow-md">
            Continue
          </button>
        </div>
      ) : (
        <>
          {hint && <p className="text-ink-35 text-[12px] mb-5 max-w-sm leading-relaxed">{hint}</p>}
          <div className="flex items-center gap-3">
            <button onClick={onAction} className="px-8 py-3.5 rounded-full bg-accent text-white font-display font-semibold text-[14px] hover:bg-accent-hover transition-all duration-200 shadow-sm hover:shadow-md">
              {actionLabel}
            </button>
            {/* Continue stays visibly disabled until macOS reports granted —
                the 1s status poll flips it on automatically. */}
            <button disabled className="px-8 py-3.5 rounded-full bg-ink-07 text-ink-35 font-display font-semibold text-[14px] cursor-not-allowed">
              Continue
            </button>
          </div>
          <button onClick={onSkip} className="mt-6 text-[12px] text-ink-35 font-medium hover:text-ink-60 transition-colors">
            {skipConsequence}
          </button>
        </>
      )}
    </div>
  )
}

function InteractionCard({
  keyLabel,
  title,
  description,
  wide
}: {
  keyLabel: string
  title: string
  description: string
  wide?: boolean
}) {
  return (
    <div className="flex items-center gap-4 p-4 rounded-2xl border border-border bg-surface-2 text-left hover:shadow-sm transition-all duration-200">
      <div className={`${wide ? 'px-3 min-w-[64px]' : 'w-12'} h-12 rounded-xl bg-dark flex items-center justify-center shrink-0 shadow-sm`}>
        <span className="text-white font-display text-[13px] font-bold whitespace-nowrap">{keyLabel}</span>
      </div>
      <div>
        <p className="text-[14px] font-semibold text-ink">{title}</p>
        <p className="text-[12px] text-ink-60 mt-0.5 leading-relaxed">{description}</p>
      </div>
    </div>
  )
}

// ─── Glyphs ───

function MicGlyph() {
  return (
    <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
      <rect x="9" y="1" width="6" height="12" rx="3" />
      <path d="M5 10a7 7 0 0 0 14 0" />
      <line x1="12" y1="17" x2="12" y2="21" />
    </svg>
  )
}

function ScreenGlyph() {
  return (
    <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
      <rect x="2" y="3" width="20" height="14" rx="2" />
      <line x1="8" y1="21" x2="16" y2="21" />
      <line x1="12" y1="17" x2="12" y2="21" />
    </svg>
  )
}

function CursorGlyph() {
  return (
    <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
      <path d="M4 4l7.5 16 2.2-6.3L20 11.5 4 4z" />
    </svg>
  )
}

function VaultGlyph() {
  return (
    <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
      <path d="M4 20h16a1 1 0 0 0 1-1V5a1 1 0 0 0-1-1H8l-4 4v11a1 1 0 0 0 1 1z" />
      <path d="M12 11v6M9 14h6" />
    </svg>
  )
}
