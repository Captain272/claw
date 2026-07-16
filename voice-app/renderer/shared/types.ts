export interface ServerConfig {
  version: number
  transform: {
    timeout_ms: number
  }
  transcribe: {
    provider: string
  }
  chunking: {
    enabled: boolean
    min_duration_ms: number
    silence_threshold_rms: number
    silence_duration_ms: number
    hard_cap_ms: number
    vad_poll_interval_ms: number
  }
  junk_detection: {
    max_length: number
    pattern: string
  }
}

/** Estimated cost plus the raw units behind it, for one time window. */
export interface UsageWindow {
  /** Estimated USD spent in this window. */
  cost: number
  inputTokens: number
  outputTokens: number
  /** Seconds of audio transcribed. */
  sttSeconds: number
}

export interface UsageSummary {
  today: UsageWindow
  month: UsageWindow
  allTime: UsageWindow
}

/** Snapshot from main-process brain probe (onboarding disclosure). */
export interface BrainInfo {
  coreHealthy: boolean
  coreMode: 'bundled' | 'python' | 'missing'
  claudeCli: boolean
  claudeCliPath: string | null
  llamaServer: boolean
}

export interface ElectronAPI {
  onRecordingStart: (callback: (mode: 'dictation' | 'instruction', sessionId?: string) => void) => void
  onRecordingStop: (callback: () => void) => void
  sendAudioReady: (buffer: ArrayBuffer, duration: number, mode: 'dictation' | 'instruction', sessionId?: string) => void
  sendAudioChunk: (buffer: ArrayBuffer, chunkIndex: number, mode: 'dictation' | 'instruction', sessionId?: string) => void
  sendAudioFinalChunk: (buffer: ArrayBuffer, chunkIndex: number, totalChunks: number, duration: number, mode: 'dictation' | 'instruction', sessionId?: string) => void
  onOutputReady: (callback: (text: string, sessionId: string) => void) => void
  onOutputFallback: (callback: (text: string, sessionId: string, message?: string) => void) => void
  onOutputError: (callback: (error: string, sessionId: string) => void) => void
  getSessions: () => Promise<Session[]>
  retrySession: (sessionId: string) => void
  onRetryStatus: (callback: (sessionId: string, status: 'processing' | 'done' | 'error', data?: Partial<Session>) => void) => void
  cancelSession: () => void
  undoCancel: () => void
  onSessionCancelled: (callback: () => void) => void
  onProcessingDiscardHint: (callback: () => void) => void
  onSessionTooShort: (callback: () => void) => void
  onEngineNotice: (callback: (reason: string) => void) => void
  sendAudioDiscarded: (mode: 'dictation' | 'instruction', sessionId?: string) => void
  getUsage: () => Promise<UsageSummary>
  resetUsage: () => Promise<UsageSummary>
  getGroqKeyStatus: () => Promise<{ hasKey: boolean; masked: string | null }>
  setGroqKey: (key: string) => Promise<{ success: boolean; masked?: string | null; error?: string }>
  testGroqKey: (key: string) => Promise<{ ok: boolean; error?: string }>
  clearGroqKey: () => void
  openExternal: (url: string) => void
  // Permissions (macOS)
  getMicPermissionStatus: () => Promise<string>
  requestMicPermission: () => Promise<boolean>
  openMicSettings: () => void
  openAccessibilitySettings: () => void
  openKeyboardSettings: () => void
  // Consolidated permissions surface (onboarding)
  permissions: {
    status: () => Promise<PermissionsStatus>
    request: (which: PermissionKind) => Promise<boolean>
  }
  permissionHelper: {
    ready: () => void
    dragStart: () => void
    dismiss: () => void
    onShow: (callback: (payload: PermissionHelperPayload) => void) => void
  }
  // On-demand Claw Core liveness probe (onboarding brain check)
  clawHealthCheck: () => Promise<boolean>
  brainInfo: () => Promise<BrainInfo>
  getVaultPath: () => Promise<string>
  setVaultPath: (path: string) => Promise<{ ok: boolean; path?: string; coreHealthy?: boolean; error?: string }>
  pickVaultFolder: () => Promise<{ ok: boolean; canceled?: boolean; path?: string; coreHealthy?: boolean; error?: string }>
  getLaunchAtLogin: () => Promise<boolean>
  setLaunchAtLogin: (enabled: boolean) => void
  // Auto-update
  onUpdateDownloaded: (callback: (version: string) => void) => void
  restartToUpdate: () => void
  // Widget mount signal
  widgetReady: () => void
  // Companion — global hotkey toggles the in-window hands-free conversation
  onCompanionToggle: (callback: () => void) => void
  // Best-effort screenshot (base64 PNG) for screen-context questions
  captureScreen: () => Promise<string | null>
  getAccessibilityStatus: () => Promise<boolean>
  requestAccessibility: () => Promise<boolean>
  setLLMProvider: (provider: 'cloud' | 'local-llm') => void
  getLLMProvider: () => Promise<string>
  setSTTProvider: (provider: 'cloud' | 'local' | 'faster-whisper' | 'dual-whisper') => void
  getSTTProvider: () => Promise<string>
  // STT Endpoint & Language (dev-only)
  setSTTEndpoint: (endpoint: 'transcriptions' | 'translations') => void
  getSTTEndpoint: () => Promise<string>
  setSTTLanguage: (language: 'auto' | 'en' | 'hi' | 'gu' | 'ar') => void
  getSTTLanguage: () => Promise<string>
  getWhisperModelStatus: () => Promise<boolean>
  getWhisperBinaryStatus: () => Promise<boolean>
  downloadWhisperModel: () => Promise<{ success: boolean; error?: string }>
  onWhisperDownloadProgress: (callback: (progress: number) => void) => void
  getFasterWhisperStatus: () => Promise<boolean>
  setupFasterWhisper: () => Promise<{ success: boolean; error?: string }>
  // Local LLM
  getLocalLLMModelStatus: () => Promise<boolean>
  getLocalLLMBinaryStatus: () => Promise<boolean>
  getLocalLLMServerStatus: () => Promise<boolean>
  downloadLocalLLMModel: () => Promise<{ success: boolean; error?: string }>
  onLocalLLMDownloadProgress: (callback: (progress: number) => void) => void
  // Settings
  setWidgetPosition: (position: 'center' | 'right') => void
  getWidgetPosition: () => Promise<string>
  setSoundFeedback: (enabled: boolean) => void
  getSoundFeedback: () => Promise<boolean>
  // Chunked transcription setting
  setChunkedTranscription: (enabled: boolean) => void
  getChunkedTranscription: () => Promise<boolean>
  // Chunk min duration override (dev-only, in ms; 0 = use server default)
  setChunkMinDuration: (ms: number) => void
  getChunkMinDuration: () => Promise<number>
  // Input language (user-facing: English / Hinglish)
  setInputLanguage: (language: 'en' | 'hinglish') => void
  getInputLanguage: () => Promise<string>
  // Dictation key + activation mode
  setDictationKey: (key: 'fn' | 'right-option') => void
  getDictationKey: () => Promise<string>
  setActivationMode: (mode: 'tap-toggle' | 'push-to-talk' | 'double-tap-push') => void
  getActivationMode: () => Promise<string>
  // Server config
  getServerConfig: () => Promise<ServerConfig>
  // Claw Core (brain) liveness — pushed from the main process every ~15s
  onClawHealth: (callback: (healthy: boolean) => void) => void
  // Buddy — cursor companion character
  buddy: {
    onState: (callback: (payload: BuddyStatePayload) => void) => void
    setState: (state: BuddyState, text?: string) => void
    toggle: () => void
  }
  // Notch island — ambient status pinned under the notch
  notch: {
    onState: (callback: (payload: NotchStatePayload) => void) => void
    setState: (state: NotchState, text?: string) => void
    ready: () => void
    /** Island rect inside the window — main hit-tests the cursor against it. */
    setRect: (rect: { x: number; y: number; w: number; h: number }) => void
    onHover: (callback: (hovering: boolean) => void) => void
    click: () => void
    /** Ask something IN THE CAPSULE (integration pitch, confirmation, alert). */
    ask: (prompt: NotchPrompt) => void
    dismiss: (id: string) => void
    /** Notch renderer: a prompt arrived / was withdrawn (null). */
    onAsk: (callback: (prompt: NotchPrompt | null) => void) => void
    /** Notch renderer: the user picked an action. */
    answer: (id: string, action: string) => void
    /** Whoever asked: the user's answer came back. */
    onAnswer: (callback: (payload: { id: string; action: string }) => void) => void
    /** Capsule menu: run a quick action (nav / report / quit). */
    menuAction: (id: string) => void
  }
  /** Main asks the app to switch tabs (from the capsule menu). */
  onNavigate: (callback: (tab: string) => void) => void
  // Presence surface (notch island / menu-bar pill / buddy-only) + puppy toggle
  setPresenceMode: (mode: PresenceMode) => void
  getPresenceMode: () => Promise<string>
  setBuddyEnabled: (enabled: boolean) => void
  getBuddyEnabled: () => Promise<boolean>
  // Tutor overlay — boxes (real AX frames) / rings (vision points) on screen
  overlay: {
    highlight: (opts: OverlayHighlightPayload) => void
    clear: () => void
    onShow: (callback: (payload: OverlayShowPayload) => void) => void
    onHide: (callback: () => void) => void
    ready: () => void
  }
  // Feature flags
  getLocalModelsEnabled: () => Promise<boolean>
  removeAllListeners: (channel: string) => void
}

// ─── Permissions (onboarding) ───

export type MediaStatus = 'not-determined' | 'granted' | 'denied' | 'restricted' | 'unknown'

export interface PermissionsStatus {
  mic: MediaStatus | string
  screen: MediaStatus | string
  accessibility: boolean
}

export type PermissionKind = 'mic' | 'screen' | 'accessibility'

// The floating "drag me into the list" card. `appName` is what macOS will PRINT
// in the privacy list — "Claw" once packaged, but "Electron" in a dev checkout,
// because the bundle genuinely is Electron.app. Claw still speaks as Claw; only
// the draggable row wears the system's name, so it matches the row being hunted.
export interface PermissionHelperPayload {
  kind: 'screen' | 'accessibility'
  appName: string
  isDev: boolean
  iconDataUrl: string
}

// ─── Tutor overlay (screen highlights) ───

/**
 * One thing to highlight on screen. Mirrors Claw Core's `targets` contract
 * (see core/router.py) — coordinates are SCREEN POINTS, top-left origin.
 *
 * `w`/`h` are present ONLY when the core resolved a REAL frame from the macOS
 * Accessibility API (kind: 'ax') — then the overlay draws a tight box around the
 * actual control. A vision-model hit (kind: 'vision') is a bare point with no
 * size, so the overlay falls back to its pulsing ring.
 */
export interface OverlayTarget {
  x: number
  y: number
  /** Real element width — AX hits only. */
  w?: number
  /** Real element height — AX hits only. */
  h?: number
  /** Caption drawn next to the target ("Merge pull request"). */
  label?: string
  /** How the core located it. */
  kind?: 'ax' | 'vision'
  /** Guide lane: the step number, so a sequence renders numbered 1..n. */
  step?: number
}

/**
 * 'overlay:highlight' payload (renderer → main). Either pass `targets` (current)
 * or a single x/y (back-compat with the original single-point call).
 */
export interface OverlayHighlightPayload {
  x?: number
  y?: number
  label?: string
  targets?: OverlayTarget[]
}

/** 'overlay:show' payload (main → overlay renderer) — WINDOW-LOCAL coordinates. */
export interface OverlayShowPayload {
  targets: OverlayTarget[]
}

// ─── Buddy (cursor companion) ───

export type BuddyState =
  | 'idle'
  | 'listening'
  | 'thinking'
  | 'speaking'
  | 'celebrating'
  | 'error'

export interface BuddyStatePayload {
  state: BuddyState
  text?: string
}

// ─── Notch island (ambient status) ───

/** Same vocabulary as the buddy — the island rides the same state relay. */
export type NotchState = BuddyState

export interface NotchStatePayload {
  state: NotchState
  text?: string
}

/**
 * A question Claw asks IN THE CAPSULE rather than inside the app window.
 *
 * An interrupt belongs where the user's eyes already are — the notch, which is
 * always on screen — not buried in a tab they'd have to go find. Same reason
 * macOS puts alerts at the top of the display and not inside whatever app
 * happened to raise them.
 */
export interface NotchPrompt {
  id: string
  title: string
  body?: string
  /** Value chips — what saying yes would unlock. Display only, not clickable. */
  chips?: string[]
  /** In order. The first is the affirmative; `quiet` renders as a muted link. */
  actions: { id: string; label: string; kind?: 'primary' | 'secondary' | 'quiet' }[]
}

/**
 * Which ambient status surface is live (settings.json `presenceMode`):
 *   'notch'      — the notch island (default)
 *   'menubar'    — the menu-bar text pill (tray.ts)
 *   'buddy-only' — neither; only the puppy carries state
 * Orthogonal to the buddy's own on/off preference — the puppy is character, the
 * island is ambient status, and they coexist.
 */
export type PresenceMode = 'notch' | 'menubar' | 'buddy-only'

export interface Session {
  id: string
  createdAt: number
  flowType: 'dictation' | 'transform' | 'quote' | 'context'
  dictationTranscript: string | null
  instructionTranscript: string | null
  selectedText: string | null
  selectedTextRole: 'quote' | 'context' | null
  output: string | null
  audioFilePath: string | null
  status: 'done' | 'error'
  errorMessage: string | null
}

export type WidgetState =
  | 'hidden'
  | 'dictation-active'
  | 'instruction-active'
  | 'chained'
  | 'processing'
  | 'output'
  | 'output-fallback'
  | 'error'
  | 'cancelled'
  | 'too-short'

declare global {
  interface Window {
    electronAPI: ElectronAPI
  }
}
