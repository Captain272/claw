import { contextBridge, ipcRenderer } from 'electron'
import type { UsageSummary } from './usageTracker'
import type { OverlayHighlightPayload, OverlayShowPayload } from '../renderer/shared/types'

const electronAPI = {
  // Recording control
  onRecordingStart: (callback: (mode: 'dictation' | 'instruction', sessionId?: string) => void) => {
    ipcRenderer.on('recording:start', (_event, mode, sessionId) => callback(mode, sessionId))
  },
  onRecordingStop: (callback: () => void) => {
    ipcRenderer.on('recording:stop', () => callback())
  },
  sendAudioReady: (buffer: ArrayBuffer, duration: number, mode: 'dictation' | 'instruction', sessionId?: string) => {
    ipcRenderer.send('audio:ready', buffer, duration, mode, sessionId)
  },
  sendAudioChunk: (buffer: ArrayBuffer, chunkIndex: number, mode: 'dictation' | 'instruction', sessionId?: string) => {
    ipcRenderer.send('audio:chunk', buffer, chunkIndex, mode, sessionId)
  },
  sendAudioFinalChunk: (buffer: ArrayBuffer, chunkIndex: number, totalChunks: number, duration: number, mode: 'dictation' | 'instruction', sessionId?: string) => {
    ipcRenderer.send('audio:final-chunk', buffer, chunkIndex, totalChunks, duration, mode, sessionId)
  },

  // Output
  onOutputReady: (callback: (text: string, sessionId: string) => void) => {
    ipcRenderer.on('output:ready', (_event, text, sessionId) => callback(text, sessionId))
  },
  onOutputFallback: (callback: (text: string, sessionId: string, message?: string) => void) => {
    ipcRenderer.on('output:fallback', (_event, text, sessionId, message) => callback(text, sessionId, message))
  },
  onOutputError: (callback: (error: string, sessionId: string) => void) => {
    ipcRenderer.on('output:error', (_event, error, sessionId) => callback(error, sessionId))
  },

  // Sessions
  getSessions: (): Promise<unknown[]> => ipcRenderer.invoke('session:list'),
  retrySession: (sessionId: string) => {
    ipcRenderer.send('session:retry', sessionId)
  },
  onRetryStatus: (callback: (sessionId: string, status: 'processing' | 'done' | 'error', data?: Record<string, unknown>) => void) => {
    ipcRenderer.on('session:retry-status', (_event, sessionId, status, data) => callback(sessionId, status, data))
  },

  // Widget
  cancelSession: () => {
    ipcRenderer.send('widget:cancel')
  },
  undoCancel: () => {
    ipcRenderer.send('widget:undo-cancel')
  },
  onSessionCancelled: (callback: () => void) => {
    ipcRenderer.on('session:cancelled', () => callback())
  },
  onProcessingDiscardHint: (callback: () => void) => {
    ipcRenderer.on('processing:show-discard-hint', () => callback())
  },
  onSessionTooShort: (callback: () => void) => {
    ipcRenderer.on('session:too-short', () => callback())
  },
  onEngineNotice: (callback: (reason: string) => void) => {
    ipcRenderer.on('session:engine-notice', (_event, reason) => callback(reason))
  },
  sendAudioDiscarded: (mode: 'dictation' | 'instruction', sessionId?: string) => {
    ipcRenderer.send('audio:discarded', mode, sessionId)
  },

  // Groq usage (local estimated cost)
  getUsage: (): Promise<UsageSummary> => ipcRenderer.invoke('usage:get'),
  resetUsage: (): Promise<UsageSummary> => ipcRenderer.invoke('usage:reset'),

  // Groq API key (BYO-key)
  getGroqKeyStatus: (): Promise<{ hasKey: boolean; masked: string | null }> => ipcRenderer.invoke('groq-key:status'),
  setGroqKey: (key: string): Promise<{ success: boolean; masked?: string | null; error?: string }> => ipcRenderer.invoke('groq-key:set', key),
  testGroqKey: (key: string): Promise<{ ok: boolean; error?: string }> => ipcRenderer.invoke('groq-key:test', key),
  clearGroqKey: () => {
    ipcRenderer.send('groq-key:clear')
  },

  openExternal: (url: string) => {
    ipcRenderer.send('open-external', url)
  },

  // Permissions (macOS)
  getMicPermissionStatus: (): Promise<string> => ipcRenderer.invoke('permissions:mic-status'),
  requestMicPermission: (): Promise<boolean> => ipcRenderer.invoke('permissions:request-mic'),
  openMicSettings: () => {
    ipcRenderer.send('permissions:open-mic-settings')
  },
  openAccessibilitySettings: () => {
    ipcRenderer.send('permissions:open-accessibility-settings')
  },
  openKeyboardSettings: () => {
    ipcRenderer.send('permissions:open-keyboard-settings')
  },

  // Auto-update
  onUpdateDownloaded: (callback: (version: string) => void) => {
    ipcRenderer.on('updater:downloaded', (_event, version) => callback(version))
  },
  restartToUpdate: () => {
    ipcRenderer.send('updater:quit-and-install')
  },

  // Widget mount signal — main process gates showHUD() on this.
  widgetReady: () => {
    ipcRenderer.send('widget:ready')
  },

  // Consolidated permissions (onboarding polls status every ~1s; request
  // triggers the native prompt or deep-links to the right Settings pane).
  permissions: {
    status: (): Promise<{ mic: string; screen: string; accessibility: boolean }> =>
      ipcRenderer.invoke('permissions:status'),
    request: (which: 'mic' | 'screen' | 'accessibility'): Promise<boolean> =>
      ipcRenderer.invoke('permissions:request', which)
  },

  // HeyClicky-style drag-into-list chip (Screen Recording / Accessibility).
  permissionHelper: {
    ready: () => ipcRenderer.send('permission-helper:ready'),
    dragStart: () => ipcRenderer.send('permission-helper:drag-start'),
    dismiss: () => ipcRenderer.send('permission-helper:dismiss'),
    onShow: (callback: (payload: { kind: 'screen' | 'accessibility'; appName: string; isDev: boolean; iconDataUrl: string }) => void) => {
      ipcRenderer.on('permission-helper:show', (_event, payload) => callback(payload))
    },
  },

  // On-demand Claw Core liveness probe (onboarding brain check).
  clawHealthCheck: (): Promise<boolean> => ipcRenderer.invoke('claw:health-check'),

  // Brain capability snapshot (core mode + claude CLI on PATH).
  brainInfo: (): Promise<import('../renderer/shared/types').BrainInfo> =>
    ipcRenderer.invoke('brain:info'),

  getVaultPath: (): Promise<string> => ipcRenderer.invoke('claw:get-vault-path'),
  setVaultPath: (vaultPath: string) => ipcRenderer.invoke('claw:set-vault-path', vaultPath),
  pickVaultFolder: () => ipcRenderer.invoke('claw:pick-vault-folder'),

  // Companion — global Cmd+D toggles the in-window hands-free conversation.
  onCompanionToggle: (callback: () => void) => {
    ipcRenderer.on('companion:toggle', () => callback())
  },
  // Best-effort screenshot (base64 PNG, or null) so the Companion can answer
  // screen-context questions. The core only reads it when the query needs it.
  captureScreen: (): Promise<string | null> => ipcRenderer.invoke('companion:capture-screen'),
  getAccessibilityStatus: (): Promise<boolean> => ipcRenderer.invoke('permissions:accessibility-status'),
  requestAccessibility: (): Promise<boolean> => ipcRenderer.invoke('permissions:request-accessibility'),

  // Settings
  setLLMProvider: (provider: 'cloud' | 'local-llm') => {
    ipcRenderer.send('settings:llm-provider', provider)
  },
  getLLMProvider: (): Promise<string> => ipcRenderer.invoke('settings:get-llm-provider'),

  // STT Settings
  setSTTProvider: (provider: 'cloud' | 'local' | 'faster-whisper' | 'dual-whisper') => {
    ipcRenderer.send('settings:stt-provider', provider)
  },
  getSTTProvider: (): Promise<string> => ipcRenderer.invoke('settings:get-stt-provider'),

  // STT Endpoint & Language (dev-only)
  setSTTEndpoint: (endpoint: string) => {
    ipcRenderer.send('settings:stt-endpoint', endpoint)
  },
  getSTTEndpoint: (): Promise<string> => ipcRenderer.invoke('settings:get-stt-endpoint'),
  setSTTLanguage: (language: string) => {
    ipcRenderer.send('settings:stt-language', language)
  },
  getSTTLanguage: (): Promise<string> => ipcRenderer.invoke('settings:get-stt-language'),

  // Whisper model management
  getWhisperModelStatus: (): Promise<boolean> => ipcRenderer.invoke('whisper:model-status'),
  getWhisperBinaryStatus: (): Promise<boolean> => ipcRenderer.invoke('whisper:binary-status'),
  downloadWhisperModel: (): Promise<{ success: boolean; error?: string }> => ipcRenderer.invoke('whisper:download-model'),
  onWhisperDownloadProgress: (callback: (progress: number) => void) => {
    ipcRenderer.on('whisper:download-progress', (_event, progress) => callback(progress))
  },

  // Faster-whisper management
  getFasterWhisperStatus: (): Promise<boolean> => ipcRenderer.invoke('faster-whisper:status'),
  setupFasterWhisper: (): Promise<{ success: boolean; error?: string }> => ipcRenderer.invoke('faster-whisper:setup'),

  // Local LLM management
  getLocalLLMModelStatus: (): Promise<boolean> => ipcRenderer.invoke('local-llm:model-status'),
  getLocalLLMBinaryStatus: (): Promise<boolean> => ipcRenderer.invoke('local-llm:binary-status'),
  getLocalLLMServerStatus: (): Promise<boolean> => ipcRenderer.invoke('local-llm:server-status'),
  downloadLocalLLMModel: (): Promise<{ success: boolean; error?: string }> => ipcRenderer.invoke('local-llm:download-model'),
  onLocalLLMDownloadProgress: (callback: (progress: number) => void) => {
    ipcRenderer.on('local-llm:download-progress', (_event, progress) => callback(progress))
  },

  // Widget position
  setWidgetPosition: (position: 'center' | 'right') => {
    ipcRenderer.send('settings:widget-position', position)
  },
  getWidgetPosition: (): Promise<string> => ipcRenderer.invoke('settings:get-widget-position'),

  // Sound feedback
  setSoundFeedback: (enabled: boolean) => {
    ipcRenderer.send('settings:sound-feedback', enabled)
  },
  getSoundFeedback: (): Promise<boolean> => ipcRenderer.invoke('settings:get-sound-feedback'),

  // Chunked transcription setting
  setChunkedTranscription: (enabled: boolean) => {
    ipcRenderer.send('settings:chunked-transcription', enabled)
  },
  getChunkedTranscription: (): Promise<boolean> => ipcRenderer.invoke('settings:get-chunked-transcription'),

  // Chunk min duration override (dev-only, in ms; 0 = use server default)
  setChunkMinDuration: (ms: number) => {
    ipcRenderer.send('settings:chunk-min-duration', ms)
  },
  getChunkMinDuration: (): Promise<number> => ipcRenderer.invoke('settings:get-chunk-min-duration'),

  // Input language (user-facing: English / Hinglish)
  setInputLanguage: (language: 'en' | 'hinglish') => {
    ipcRenderer.send('settings:input-language', language)
  },
  getInputLanguage: (): Promise<string> => ipcRenderer.invoke('settings:get-input-language'),

  // Dictation key + activation mode
  setDictationKey: (key: 'fn' | 'right-option') => {
    ipcRenderer.send('settings:dictation-key', key)
  },
  getDictationKey: (): Promise<string> => ipcRenderer.invoke('settings:get-dictation-key'),
  setActivationMode: (mode: 'tap-toggle' | 'push-to-talk' | 'double-tap-push') => {
    ipcRenderer.send('settings:activation-mode', mode)
  },
  getActivationMode: (): Promise<string> => ipcRenderer.invoke('settings:get-activation-mode'),

  setLaunchAtLogin: (enabled: boolean) => {
    ipcRenderer.send('settings:launch-at-login', enabled)
  },
  getLaunchAtLogin: (): Promise<boolean> => ipcRenderer.invoke('settings:get-launch-at-login'),

  // Server config
  getServerConfig: (): Promise<Record<string, unknown>> => ipcRenderer.invoke('config:get'),

  // Claw Core (brain) liveness — pushed from the main process every ~15s
  onClawHealth: (callback: (healthy: boolean) => void) => {
    ipcRenderer.on('claw:health', (_event, healthy) => callback(healthy))
  },

  // Buddy — cursor companion character. setState relays renderer→main→buddy
  // window (Companion runs in the main window; the character lives in its own).
  buddy: {
    onState: (callback: (payload: { state: string; text?: string }) => void) => {
      ipcRenderer.on('buddy:state', (_event, payload) => callback(payload))
    },
    setState: (state: string, text?: string) => {
      ipcRenderer.send('buddy:set-state', state, text)
    },
    toggle: () => {
      ipcRenderer.send('buddy:toggle')
    }
  },

  // Notch island — ambient status pinned under the notch (electron/notch.ts).
  // setState relays renderer→main→notch window. NOTE: the island ALSO listens to
  // the existing 'buddy:set-state' relay, so anything already driving the buddy
  // drives the notch too; this channel is for talking to it explicitly.
  // setRect/onHover are the click-through dance: the window is click-through, and
  // the island reports its own rect so the main process can hit-test the cursor
  // against it and make the window interactive only while the cursor is on the art
  // (see the note at the top of electron/notch.ts).
  notch: {
    onState: (callback: (payload: { state: string; text?: string }) => void) => {
      ipcRenderer.on('notch:state', (_event, payload) => callback(payload))
    },
    setState: (state: string, text?: string) => {
      ipcRenderer.send('notch:set-state', state, text)
    },
    ready: () => {
      ipcRenderer.send('notch:ready')
    },
    setRect: (rect: { x: number; y: number; w: number; h: number }) => {
      ipcRenderer.send('notch:rect', rect)
    },
    onHover: (callback: (hovering: boolean) => void) => {
      ipcRenderer.on('notch:hover', (_event, hovering) => callback(hovering))
    },
    click: () => {
      ipcRenderer.send('notch:click')
    },
    // Ask in the capsule instead of inside the app window — an alert you have to
    // go and find isn't an alert. The answer is broadcast back to every window,
    // so the asker hears it without the notch knowing who asked.
    ask: (prompt: unknown) => {
      ipcRenderer.send('notch:ask', prompt)
    },
    dismiss: (id: string) => {
      ipcRenderer.send('notch:dismiss', id)
    },
    onAsk: (callback: (prompt: unknown) => void) => {
      ipcRenderer.on('notch:ask', (_event, prompt) => callback(prompt))
    },
    answer: (id: string, action: string) => {
      ipcRenderer.send('notch:answer', { id, action })
    },
    onAnswer: (callback: (payload: { id: string; action: string }) => void) => {
      ipcRenderer.on('notch:answer', (_event, payload) => callback(payload))
    },
    menuAction: (id: string) => {
      ipcRenderer.send('notch:menu-action', id)
    }
  },
  onNavigate: (callback: (tab: string) => void) => {
    ipcRenderer.on('app:navigate', (_event, tab) => callback(tab))
  },

  // Presence surface — which ambient status surface is live:
  // 'notch' (default) | 'menubar' (the tray text pill) | 'buddy-only'.
  // The buddy is a SEPARATE preference (getBuddyEnabled/setBuddyEnabled) — the
  // puppy and the island coexist.
  setPresenceMode: (mode: 'notch' | 'menubar' | 'buddy-only') => {
    ipcRenderer.send('settings:presence-mode', mode)
  },
  getPresenceMode: (): Promise<string> => ipcRenderer.invoke('settings:get-presence-mode'),
  setBuddyEnabled: (enabled: boolean) => {
    ipcRenderer.send('settings:buddy-enabled', enabled)
  },
  getBuddyEnabled: (): Promise<boolean> => ipcRenderer.invoke('settings:get-buddy-enabled'),

  // Tutor overlay — highlight what Claw is pointing at. Pass `targets` (from the
  // core's `targets` contract): each one with a real w/h (an Accessibility hit) is
  // drawn as a tight BOX around the actual control, each bare x/y (a vision hit)
  // as the pulsing ring. A single {x, y, label} still works — back-compat with the
  // original single-point call. Coordinates are SCREEN points; main picks the
  // display containing them and converts to window-local coords for onShow.
  overlay: {
    highlight: (opts: OverlayHighlightPayload) => {
      ipcRenderer.send('overlay:highlight', opts)
    },
    clear: () => {
      ipcRenderer.send('overlay:clear')
    },
    onShow: (callback: (payload: OverlayShowPayload) => void) => {
      ipcRenderer.on('overlay:show', (_event, payload) => callback(payload))
    },
    onHide: (callback: () => void) => {
      ipcRenderer.on('overlay:hide', () => callback())
    },
    // Overlay renderer mount signal — main gates the first 'overlay:show' on this.
    ready: () => {
      ipcRenderer.send('overlay:ready')
    }
  },

  // Feature flags
  getLocalModelsEnabled: (): Promise<boolean> => ipcRenderer.invoke('config:local-models-enabled'),

  // Cleanup
  removeAllListeners: (channel: string) => {
    ipcRenderer.removeAllListeners(channel)
  }
}

contextBridge.exposeInMainWorld('electronAPI', electronAPI)
