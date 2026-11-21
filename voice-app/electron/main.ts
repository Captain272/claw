// Prevent EPIPE crashes when writing to broken pipes
process.stdout?.on('error', (err) => {
  if ((err as NodeJS.ErrnoException).code === 'EPIPE') return
})
process.stderr?.on('error', (err) => {
  if ((err as NodeJS.ErrnoException).code === 'EPIPE') return
})

import { app, BrowserWindow, ipcMain, globalShortcut, shell, systemPreferences, dialog } from 'electron'
import { readFileSync, writeFileSync, unlinkSync } from 'fs'
import path from 'path'
import { keyboardManager, KeyboardEvent } from './keyboard'
import { startBackend, stopBackend, restartBackend } from './backend'
import { startShotServer } from './screenshotServer'
import { getBrainInfo } from './brainInfo'
import { getVaultPath, setVaultPath } from './clawConfig'
import { sessionManager, cleanTranscript } from './sessionManager'
import { whisperManager } from './whisper'
import { fasterWhisperManager } from './fasterWhisper'
import { localLLMManager } from './localLLM'
import { initDB, saveSession, getSessions, getSession, updateSessionResult, closeDB } from './db'
import { getUsageSummary, resetUsage } from './usageTracker'
import { getAudioFilePath, loadAudioFile } from './audio'
import { pipelineTranscribe, getCachedConfig } from './api'
import { createTray, setTrayClawHealth, getTray } from './tray'
import { features } from './featureFlags'
import { clawHealthy, captureScreen } from './clawCore'
import { registerPermissionsIPC } from './permissions'
import { registerPermissionHelperIPC } from './permissionHelper'
import { initErrorLogger, broadcastError } from './errorLogger'
import { setApiKey, clearApiKey, hasApiKey, getMaskedKey } from './keyStore'
import { validateApiKey } from './groq'
import { setupAutoUpdater, quitAndInstall } from './autoUpdater'
import { initBuddy, stopBuddy, isBuddyEnabled, setBuddyEnabled } from './buddy'
import { initOverlay, destroyOverlay } from './overlay'
import { initNotch, stopNotch, getPresenceMode, onPresenceModeChanged } from './notch'
import { startAmbientIdle, stopAmbientIdle, noteAmbientState } from './ambientIdle'
import {
  createMainWindow,
  createWidgetWindow,
  showMainWindow,
  getMainWindow,
  setHUDPosition,
  markHUDReady
} from './windowManager'

// Simple JSON settings persistence
function getSettingsPath(): string {
  return path.join(app.getPath('userData'), 'settings.json')
}

function loadSettings(): Record<string, unknown> {
  try {
    return JSON.parse(readFileSync(getSettingsPath(), 'utf-8'))
  } catch {
    return {}
  }
}

function saveSetting(key: string, value: unknown): void {
  const settings = loadSettings()
  settings[key] = value
  writeFileSync(getSettingsPath(), JSON.stringify(settings, null, 2))
}

function restoreSettings(): void {
  const settings = loadSettings()
  if (typeof settings.llmProvider === 'string') {
    // Normalize legacy provider values → 'cloud'
    let normalized = settings.llmProvider === 'local-llm' ? 'local-llm' as const : 'cloud' as const
    if (!features.localModels && normalized === 'local-llm') {
      console.log('[main] features.localModels=false — normalizing LLM provider local-llm → cloud')
      normalized = 'cloud'
      saveSetting('llmProvider', 'cloud')
    }
    sessionManager.setLLMProvider(normalized)
    console.log('[main] Restored LLM provider from settings:', settings.llmProvider, '→', normalized)
  }
  if (settings.sttProvider === 'cloud' || settings.sttProvider === 'local' || settings.sttProvider === 'faster-whisper' || settings.sttProvider === 'dual-whisper') {
    let sttValue = settings.sttProvider
    // 'local' is user-selectable always (whisper.cpp ships with the app).
    // 'faster-whisper' still requires the dev flag (needs Python setup).
    if (!features.localModels && sttValue === 'faster-whisper') {
      console.log(`[main] features.localModels=false — normalizing STT provider ${sttValue} → cloud`)
      sttValue = 'cloud'
      saveSetting('sttProvider', 'cloud')
    }
    sessionManager.setSTTProvider(sttValue as 'cloud' | 'local' | 'faster-whisper' | 'dual-whisper')
    console.log('[main] Restored STT provider from settings:', settings.sttProvider, '→', sttValue)
  }
  // Pipeline is always on (default true in sessionManager)
  // Restore widget position
  if (settings.widgetPosition === 'center' || settings.widgetPosition === 'right') {
    setHUDPosition(settings.widgetPosition)
    console.log('[main] Restored widget position from settings:', settings.widgetPosition)
  }
  // Restore STT endpoint (dev-only)
  if (settings.sttEndpoint === 'transcriptions' || settings.sttEndpoint === 'translations') {
    sessionManager.setSTTEndpoint(settings.sttEndpoint)
    console.log('[main] Restored STT endpoint from settings:', settings.sttEndpoint)
  }
  // Restore STT language (dev-only)
  if (typeof settings.sttLanguage === 'string' && ['auto', 'en', 'hi', 'gu', 'ar'].includes(settings.sttLanguage)) {
    sessionManager.setSTTLanguage(settings.sttLanguage)
    console.log('[main] Restored STT language from settings:', settings.sttLanguage)
  }
  // Restore chunk min duration override (dev-only, persisted for convenience)
  // No runtime action needed — value is read by renderer at recording start via IPC
  if (typeof settings.chunkMinDuration === 'number' && settings.chunkMinDuration > 0) {
    console.log('[main] Restored chunkMinDuration from settings:', settings.chunkMinDuration)
  }
  // Restore input language (user-facing)
  if (settings.inputLanguage === 'en' || settings.inputLanguage === 'hinglish') {
    sessionManager.setInputLanguage(settings.inputLanguage)
    console.log('[main] Restored inputLanguage from settings:', settings.inputLanguage)
  }
  // Restore dictation key preference
  if (settings.dictationKey === 'fn' || settings.dictationKey === 'right-option') {
    keyboardManager.setDictationKey(settings.dictationKey)
    console.log('[main] Restored dictationKey from settings:', settings.dictationKey)
  }
  // Restore activation mode preference
  if (settings.activationMode === 'tap-toggle' || settings.activationMode === 'push-to-talk' || settings.activationMode === 'double-tap-push') {
    keyboardManager.setActivationMode(settings.activationMode)
    console.log('[main] Restored activationMode from settings:', settings.activationMode)
  }
  // Launch at login (macOS login item — default on for a menubar app).
  //
  // PACKAGED ONLY. In dev the running binary is node_modules/.../Electron.app, so
  // this registered a login item pointing at BARE ELECTRON — and every reboot
  // launched it with no app to run, i.e. Electron's stock welcome screen, looking
  // for all the world like Claw had crashed on boot. Never register a login item
  // for a binary that isn't the real app.
  const launchAtLogin = settings.launchAtLogin !== false
  if (process.platform === 'darwin' && app.isPackaged) {
    app.setLoginItemSettings({ openAtLogin: launchAtLogin, openAsHidden: true })
    console.log('[main] Restored launchAtLogin:', launchAtLogin)
  }
}

// ─── Claw Core (brain) liveness polling ───
// Polls clawHealthy() and pushes the result to all windows over 'claw:health'
// so the UI can show a "brain offline" state instead of a failed-fetch toast.
const CLAW_HEALTH_POLL_MS = 15_000
let clawHealthInterval: ReturnType<typeof setInterval> | null = null
let lastClawHealthy: boolean | null = null

async function pollClawHealth(): Promise<void> {
  const healthy = await clawHealthy()
  if (healthy !== lastClawHealthy) {
    console.log('[main] Claw Core health:', healthy ? 'online' : 'offline')
  }
  lastClawHealthy = healthy
  // Menu-bar status pill: offline overrides the buddy-state text.
  setTrayClawHealth(healthy)
  syncTrayPill()
  try {
    for (const win of BrowserWindow.getAllWindows()) {
      win.webContents.send('claw:health', healthy)
    }
  } catch { /* ignore broadcast errors */ }
}

function startClawHealthPolling(): void {
  if (clawHealthInterval) return
  pollClawHealth()
  clawHealthInterval = setInterval(pollClawHealth, CLAW_HEALTH_POLL_MS)
}

function stopClawHealthPolling(): void {
  if (clawHealthInterval) {
    clearInterval(clawHealthInterval)
    clawHealthInterval = null
  }
}

// ─── Presence surface ───
// Exactly ONE ambient status surface is live at a time (settings.json
// `presenceMode`): the notch island (default), the menu-bar text pill, or neither
// ("buddy-only" — the puppy carries state on its own). tray.ts owns the text pill
// and writes it from the 'buddy:set-state' relay + the health poll; outside
// 'menubar' mode we blank it right after, so the two surfaces never double up.
// The buddy is a SEPARATE preference — the island is ambient status, the puppy is
// character, and they coexist.
function syncTrayPill(): void {
  if (getPresenceMode() === 'menubar') return
  try {
    getTray()?.setTitle('')
  } catch { /* setTitle is macOS-only */ }
}

// ─── Retry session from saved audio ───
const retryingSessionIds = new Set<string>()

async function retrySessionFromAudio(sessionId: string): Promise<void> {
  const mainWindow = getMainWindow()
  if (!mainWindow?.webContents) return

  if (retryingSessionIds.has(sessionId)) {
    console.log('[retry] Already retrying session:', sessionId)
    return
  }

  retryingSessionIds.add(sessionId)

  try {
    // 1. Load session from DB
    const dbSession = getSession(sessionId)
    if (!dbSession) throw new Error('Session not found')

    // 2. Load audio buffer (try dictation first, then instruction)
    const audioBuffer = loadAudioFile(sessionId + '-dictation')
      || loadAudioFile(sessionId + '-instruction')
    if (!audioBuffer) throw new Error('Audio file not found or unreadable')

    // 3. Notify renderer: retry started
    mainWindow.webContents.send('session:retry-status', sessionId, 'processing')

    // 4. Need either a Groq key or the on-device model for transcription
    if (!hasApiKey() && !whisperManager.isAvailable()) {
      throw new Error('Add a Groq key in Settings, or wait for the on-device model to finish downloading.')
    }

    // 5. Transcribe audio using current STT provider
    const sttProvider = sessionManager.getSTTProvider()

    console.log('[retry] Transcribing audio, STT:', sttProvider)

    let transcript: string
    const useFasterWhisper = features.localModels && sttProvider === 'faster-whisper' && fasterWhisperManager.isReady()
    const useLocalWhisper = features.localModels && sttProvider === 'local' && whisperManager.isModelReady() && whisperManager.isBinaryReady()

    if (useFasterWhisper) {
      transcript = await fasterWhisperManager.transcribe(audioBuffer)
    } else if (useLocalWhisper) {
      transcript = await whisperManager.transcribe(audioBuffer)
    } else {
      transcript = await pipelineTranscribe(audioBuffer, {
        sttEndpoint: sessionManager.getSTTEndpoint(),
        sttLanguage: sessionManager.getEffectiveSTTLanguage(),
        inputLanguage: sessionManager.getInputLanguage(),
      })
    }

    console.log('[retry] Transcript:', transcript)

    if (!transcript || transcript.trim() === '' || transcript === '[BLANK_AUDIO]') {
      throw new Error('Audio could not be transcribed (empty or blank)')
    }

    // 6. Raw-by-default: retry just re-transcribes and cleans (no LLM)
    const output = cleanTranscript(transcript)
    const errorMessage: string | null = null

    // 7. Update DB
    updateSessionResult(sessionId, {
      dictationTranscript: transcript,
      output,
      status: 'done',
      errorMessage,
      flowType: 'dictation'
    })

    // 8. Notify renderer: done
    mainWindow.webContents.send('session:retry-status', sessionId, 'done', {
      dictationTranscript: transcript,
      output,
      status: 'done',
      errorMessage,
      flowType: 'dictation'
    })

    console.log('[retry] ✅ Session retried successfully:', sessionId)

  } catch (err) {
    const errorMsg = err instanceof Error ? err.message : 'Retry failed'
    console.error('[retry] ❌ Error:', errorMsg)

    broadcastError('session/retry', errorMsg)

    updateSessionResult(sessionId, {
      dictationTranscript: null,
      output: null,
      status: 'error',
      errorMessage: errorMsg
    })

    const mainWindow = getMainWindow()
    mainWindow?.webContents.send('session:retry-status', sessionId, 'error', {
      status: 'error',
      errorMessage: errorMsg
    })
  } finally {
    retryingSessionIds.delete(sessionId)
  }
}

function setupKeyboard(): void {
  keyboardManager.on('keyboard', (event: KeyboardEvent) => {
    console.log('[main] Keyboard event:', event)

    switch (event.type) {
      case 'session-start':
        sessionManager.startSession(event.mode)
        break
      case 'chain-start':
        sessionManager.chainSession(event.mode)
        break
      case 'session-stop':
        sessionManager.stopRecording(event.mode)
        break
      case 'chain-expired':
        if (sessionManager.processing) {
          console.log('[main] Ignoring chain-expired — still processing previous session')
          break
        }
        sessionManager.processSession()
        break
    }
  })

  // Escape key shortcut — registered during recording AND processing
  // During recording: Escape cancels with undo window
  // During processing: Escape discards the in-flight API calls
  sessionManager.onRecordingStarted = () => {
    if (escapeOwner === 'none') {
      try {
        globalShortcut.register('Escape', () => {
          if (sessionManager.processing) {
            console.log('[main] Escape during processing — cancelling session')
            sessionManager.cancelSession()
          } else {
            sessionManager.cancelSessionWithUndo()
          }
        })
        escapeOwner = 'dictation'
        if (escapeWatchdog) clearTimeout(escapeWatchdog)
        escapeWatchdog = setTimeout(
          () => releaseEscape(`watchdog (${ESCAPE_MAX_HOLD_MS}ms with no session end)`),
          ESCAPE_MAX_HOLD_MS)
      } catch (err) {
        console.warn('[main] Failed to register Escape shortcut:', err)
      }
    }
  }

  sessionManager.onRecordingStopped = () => {
    // Don't unregister Escape here — keep it registered through processing
    // so user can press Esc to discard during API calls.
    // Escape will be unregistered in onSessionEnded instead.
  }

  // When a session ends (cancel, Escape, processing done), reset keyboard state
  // and unregister the Escape shortcut
  sessionManager.onSessionEnded = () => {
    keyboardManager.resetState()
    releaseEscape('session ended')
  }

  // When a session-start/chain/stop is rejected (during processing),
  // reset keyboard toggle state so it doesn't get stuck.
  // Don't unregister Escape — it should stay active during processing.
  sessionManager.onSessionRejected = () => {
    keyboardManager.resetState()
  }

  keyboardManager.start()
}

// Escape-key ownership (registered only during an active dictation session).
// Escape is a SYSTEM-WIDE grab: while Claw holds it, no other app sees the key. That
// is tolerable for the seconds a session lasts and intolerable for any longer, so a
// watchdog hands it back even if a session never reports that it ended.
let escapeOwner: 'none' | 'dictation' = 'none'
let escapeWatchdog: ReturnType<typeof setTimeout> | null = null
const ESCAPE_MAX_HOLD_MS = 120_000

function releaseEscape(reason: string): void {
  if (escapeWatchdog) { clearTimeout(escapeWatchdog); escapeWatchdog = null }
  if (escapeOwner !== 'dictation') return
  try {
    globalShortcut.unregister('Escape')
  } catch {
    // Ignore — may not be registered
  }
  escapeOwner = 'none'
  console.log('[main] Escape released → %s', reason)
}

function setupSessionPersistence(): void {
  sessionManager.onSessionComplete = (session) => {
    const audioPath = getAudioFilePath(session.sessionId + '-dictation') || getAudioFilePath(session.sessionId + '-instruction')
    saveSession({
      sessionId: session.sessionId,
      flowType: session.flowType,
      dictationTranscript: session.dictationTranscript,
      instructionTranscript: session.instructionTranscript,
      selectedText: session.selectedText,
      selectedTextRole: session.selectedTextRole,
      output: session.output,
      audioFilePath: audioPath,
      status: session.status,
      errorMessage: session.errorMessage,
      createdAt: session.createdAt
    })
    console.log('[main] Session saved:', session.sessionId, session.status)
  }
}

function setupIPC(): void {
  // Presence surface (see syncTrayPill above). This listener is registered AFTER
  // createTray(), and ipcMain fans out in registration order, so we get the last
  // word on the menu-bar title whenever the tray has just written one.
  ipcMain.on('buddy:set-state', (_e, state: string) => {
    syncTrayPill()
    noteAmbientState(state)   // busy -> keep the ambient surfaces visible
  })

  // The capsule menu (control-center dropdown docked under the notch).
  ipcMain.on('notch:menu-action', (_e, id: string) => {
    const navTabs = ['companion', 'history', 'voice', 'skills', 'agents', 'settings', 'privacy']
    if (navTabs.includes(id)) {
      showMainWindow()
      getMainWindow()?.webContents.send('app:navigate', id)
      return
    }
    if (id === 'open') { showMainWindow(); return }
    if (id === 'report-bug') {
      shell.openExternal('mailto:support@hamhey.com?subject=Claw%20bug%20report')
      return
    }
    if (id === 'quit') { app.quit() }
  })
  onPresenceModeChanged((mode) => {
    // Switching back to 'menubar' must repaint the title the tray blanked; the
    // health setter re-renders it from the tray's own pill state.
    if (mode === 'menubar') setTrayClawHealth(lastClawHealthy !== false)
    else syncTrayPill()
  })

  // Buddy on/off from Settings (the tray checkbox already had this).
  ipcMain.on('settings:buddy-enabled', (_event, enabled: boolean) => setBuddyEnabled(!!enabled))
  ipcMain.handle('settings:get-buddy-enabled', () => isBuddyEnabled())

  ipcMain.on('widget:cancel', () => {
    console.log('[main] Session cancelled')
    sessionManager.cancelSession()
  })

  ipcMain.on('widget:undo-cancel', () => {
    console.log('[main] Undo cancel requested')
    sessionManager.undoCancel()
  })

  ipcMain.on('audio:discarded', (_event, mode: string, sessionId?: string) => {
    console.log('[main] Audio discarded (too short), mode:', mode)
    sessionManager.discardSession(sessionId)
  })

  ipcMain.on('audio:ready', (_event, buffer: ArrayBuffer, duration: number, mode: 'dictation' | 'instruction', sessionId?: string) => {
    console.log('[main] Audio received, mode:', mode, 'duration:', duration, 'bytes:', buffer.byteLength)
    sessionManager.receiveAudio(Buffer.from(buffer), duration, mode, sessionId)
  })

  ipcMain.on('audio:chunk', (_event, buffer: ArrayBuffer, chunkIndex: number, mode: 'dictation' | 'instruction', sessionId?: string) => {
    console.log(`[main] Audio chunk ${chunkIndex} received (${buffer.byteLength} bytes, mode: ${mode})`)
    sessionManager.receiveAudioChunk(Buffer.from(buffer), chunkIndex, mode, sessionId)
  })

  ipcMain.on('audio:final-chunk', (_event, buffer: ArrayBuffer, chunkIndex: number, totalChunks: number, duration: number, mode: 'dictation' | 'instruction', sessionId?: string) => {
    console.log(`[main] Final audio chunk ${chunkIndex} received (${buffer.byteLength} bytes, totalChunks: ${totalChunks}, mode: ${mode})`)
    sessionManager.receiveAudioFinalChunk(Buffer.from(buffer), chunkIndex, totalChunks, duration, mode, sessionId)
  })

  ipcMain.on('session:retry', (_event, sessionId: string) => {
    console.log('[main] Retry session:', sessionId)
    retrySessionFromAudio(sessionId)
  })

  // ─── Groq API key (BYO-key) ───
  ipcMain.handle('groq-key:status', () => {
    return { hasKey: hasApiKey(), masked: getMaskedKey() }
  })

  ipcMain.handle('groq-key:set', (_event, key: string) => {
    try {
      setApiKey(key)
      return { success: true, masked: getMaskedKey() }
    } catch (err) {
      return { success: false, error: err instanceof Error ? err.message : 'Failed to save key' }
    }
  })

  ipcMain.handle('groq-key:test', async (_event, key: string) => {
    return validateApiKey(key)
  })

  ipcMain.on('groq-key:clear', () => {
    clearApiKey()
  })

  // Server config — renderer can read cached config
  ipcMain.handle('config:get', () => {
    return getCachedConfig()
  })

  ipcMain.on('settings:llm-provider', (_event, provider: string) => {
    if (!features.localModels && provider === 'local-llm') return
    console.log('[main] LLM provider changed to:', provider)
    if (provider === 'cloud' || provider === 'local-llm') {
      sessionManager.setLLMProvider(provider)
      saveSetting('llmProvider', provider)

      // Start/stop local LLM server based on provider selection
      if (provider === 'local-llm') {
        if (localLLMManager.isModelReady() && localLLMManager.isBinaryReady()) {
          localLLMManager.startServer().catch((err) => {
            console.warn('[main] Failed to start local LLM server:', err instanceof Error ? err.message : err)
          })
        }
      } else {
        localLLMManager.stopServer()
      }
    }
  })

  ipcMain.handle('settings:get-llm-provider', () => {
    return sessionManager.getLLMProvider()
  })

  // STT provider settings
  ipcMain.on('settings:stt-provider', (_event, provider: string) => {
    if (!features.localModels && provider === 'faster-whisper') return
    console.log('[main] STT provider changed to:', provider)
    if (provider === 'cloud' || provider === 'local' || provider === 'faster-whisper' || provider === 'dual-whisper') {
      sessionManager.setSTTProvider(provider)
      saveSetting('sttProvider', provider)

      // Start/stop faster-whisper server based on provider selection
      if (provider === 'faster-whisper') {
        fasterWhisperManager.startServer().catch((err) => {
          console.warn('[main] Failed to start faster-whisper server:', err instanceof Error ? err.message : err)
        })
      } else {
        fasterWhisperManager.stopServer()
      }
    }
  })

  ipcMain.handle('settings:get-stt-provider', () => {
    return sessionManager.getSTTProvider()
  })

  // STT Endpoint (dev setting): transcriptions vs translations
  ipcMain.on('settings:stt-endpoint', (_event, endpoint: string) => {
    console.log('[main] STT endpoint changed to:', endpoint)
    if (endpoint === 'transcriptions' || endpoint === 'translations') {
      sessionManager.setSTTEndpoint(endpoint)
      saveSetting('sttEndpoint', endpoint)
    }
  })

  ipcMain.handle('settings:get-stt-endpoint', () => {
    return sessionManager.getSTTEndpoint()
  })

  // STT Language (dev setting): auto, en, hi, gu, ar
  ipcMain.on('settings:stt-language', (_event, language: string) => {
    console.log('[main] STT language changed to:', language)
    if (['auto', 'en', 'hi', 'gu', 'ar'].includes(language)) {
      sessionManager.setSTTLanguage(language)
      saveSetting('sttLanguage', language)
    }
  })

  ipcMain.handle('settings:get-stt-language', () => {
    return sessionManager.getSTTLanguage()
  })

  // Whisper model management
  ipcMain.handle('whisper:model-status', () => {
    if (!features.localModels) return false
    return whisperManager.isModelReady()
  })

  ipcMain.handle('whisper:binary-status', () => {
    if (!features.localModels) return false
    return whisperManager.isBinaryReady()
  })

  ipcMain.handle('whisper:download-model', async () => {
    if (!features.localModels) return { success: false, error: 'Local models are disabled' }
    try {
      await whisperManager.downloadModel((progress) => {
        const mainWindow = getMainWindow()
        if (mainWindow?.webContents) {
          mainWindow.webContents.send('whisper:download-progress', progress)
        }
      })
      return { success: true }
    } catch (err) {
      return { success: false, error: err instanceof Error ? err.message : 'Download failed' }
    }
  })

  // Faster-whisper management
  ipcMain.handle('faster-whisper:status', () => {
    if (!features.localModels) return false
    return fasterWhisperManager.isReady()
  })

  ipcMain.handle('faster-whisper:setup', async () => {
    if (!features.localModels) return { success: false, error: 'Local models are disabled' }
    try {
      const { execSync } = require('child_process')
      const scriptPath = path.join(app.getAppPath(), 'scripts', 'setup-faster-whisper.js')
      execSync(`node "${scriptPath}"`, { timeout: 600_000, stdio: 'inherit' })
      return { success: true }
    } catch (err) {
      return { success: false, error: err instanceof Error ? err.message : 'Setup failed' }
    }
  })

  // ─── Local LLM management ───
  ipcMain.handle('local-llm:model-status', () => {
    if (!features.localModels) return false
    return localLLMManager.isModelReady()
  })

  ipcMain.handle('local-llm:binary-status', () => {
    if (!features.localModels) return false
    return localLLMManager.isBinaryReady()
  })

  ipcMain.handle('local-llm:server-status', () => {
    if (!features.localModels) return false
    return localLLMManager.isServerRunning()
  })

  ipcMain.handle('local-llm:download-model', async () => {
    if (!features.localModels) return { success: false, error: 'Local models are disabled' }
    try {
      await localLLMManager.downloadModel((progress) => {
        const mainWindow = getMainWindow()
        if (mainWindow?.webContents) {
          mainWindow.webContents.send('local-llm:download-progress', progress)
        }
      })
      // Auto-start server after download if local-llm is selected
      if (sessionManager.getLLMProvider() === 'local-llm' && localLLMManager.isBinaryReady()) {
        localLLMManager.startServer().catch((err) => {
          console.warn('[main] Failed to start local LLM server after download:', err instanceof Error ? err.message : err)
        })
      }
      return { success: true }
    } catch (err) {
      return { success: false, error: err instanceof Error ? err.message : 'Download failed' }
    }
  })

  // ─── Feature flag query ───
  ipcMain.handle('config:local-models-enabled', () => features.localModels)

  // ─── Companion screen capture ───
  // The in-window Companion attaches a screenshot to /listen so screen-context
  // questions ("what's on my screen?") reach the vision lane. Best-effort:
  // returns base64 PNG, or null if screen recording isn't permitted / capture
  // failed — the turn proceeds without an image, same as before.
  ipcMain.handle('companion:capture-screen', async () => {
    try {
      const shot = await captureScreen()
      if (!shot) return null
      try {
        return readFileSync(shot).toString('base64')
      } finally {
        try { unlinkSync(shot) } catch { /* temp file already gone */ }
      }
    } catch {
      return null
    }
  })

  // Widget position settings
  ipcMain.on('settings:widget-position', (_event, position: string) => {
    console.log('[main] Widget position changed to:', position)
    if (position === 'center' || position === 'right') {
      setHUDPosition(position)
      saveSetting('widgetPosition', position)
    }
  })

  ipcMain.handle('settings:get-widget-position', () => {
    return loadSettings().widgetPosition || 'center'
  })

  // Sound feedback settings
  ipcMain.on('settings:sound-feedback', (_event, enabled: boolean) => {
    console.log('[main] Sound feedback changed to:', enabled)
    saveSetting('soundFeedback', enabled)
  })

  ipcMain.handle('settings:get-sound-feedback', () => {
    return loadSettings().soundFeedback !== false // default true
  })

  // Input language setting (user-facing, NOT dev-gated)
  ipcMain.on('settings:input-language', (_event, language: string) => {
    console.log('[main] Input language changed to:', language)
    if (language === 'en' || language === 'hinglish') {
      sessionManager.setInputLanguage(language)
      saveSetting('inputLanguage', language)
    }
  })

  ipcMain.handle('settings:get-input-language', () => {
    return loadSettings().inputLanguage || 'en'
  })

  // Dictation key setting
  ipcMain.on('settings:dictation-key', (_event, key: string) => {
    console.log('[main] Dictation key changed to:', key)
    if (key === 'fn' || key === 'right-option') {
      keyboardManager.setDictationKey(key)
      saveSetting('dictationKey', key)
    }
  })

  ipcMain.handle('settings:get-dictation-key', () => {
    return loadSettings().dictationKey || 'fn'
  })

  // Activation mode setting
  ipcMain.on('settings:activation-mode', (_event, mode: string) => {
    console.log('[main] Activation mode changed to:', mode)
    if (mode === 'tap-toggle' || mode === 'push-to-talk' || mode === 'double-tap-push') {
      keyboardManager.setActivationMode(mode)
      saveSetting('activationMode', mode)
    }
  })

  ipcMain.handle('settings:get-activation-mode', () => {
    return loadSettings().activationMode || 'tap-toggle'
  })

  // Launch at login (macOS login item). Packaged only — see the note in the
  // settings restore above: registering this in dev points the login item at
  // bare Electron, which greets you with the welcome screen on every reboot.
  // The preference is still SAVED in dev, so it takes effect once packaged.
  ipcMain.on('settings:launch-at-login', (_event, enabled: boolean) => {
    console.log('[main] Launch at login changed to:', enabled)
    saveSetting('launchAtLogin', enabled)
    if (process.platform === 'darwin' && app.isPackaged) {
      app.setLoginItemSettings({ openAtLogin: enabled, openAsHidden: true })
    }
  })

  ipcMain.handle('settings:get-launch-at-login', () => {
    return loadSettings().launchAtLogin !== false // default true
  })

  // Chunked transcription setting
  ipcMain.on('settings:chunked-transcription', (_event, enabled: boolean) => {
    console.log('[main] Chunked transcription changed to:', enabled)
    saveSetting('chunkedTranscription', enabled)
  })

  ipcMain.handle('settings:get-chunked-transcription', () => {
    return loadSettings().chunkedTranscription !== false // default true (chunked on)
  })

  // Chunk min duration override (dev setting, in ms; 0 = use default)
  ipcMain.on('settings:chunk-min-duration', (_event, ms: number) => {
    console.log('[main] Chunk min duration changed to:', ms)
    saveSetting('chunkMinDuration', ms)
  })

  ipcMain.handle('settings:get-chunk-min-duration', () => {
    return loadSettings().chunkMinDuration || 0
  })

  ipcMain.handle('session:list', async () => {
    return getSessions()
  })

  // ─── Groq usage (local estimated cost) ───
  ipcMain.handle('usage:get', () => {
    return getUsageSummary()
  })

  ipcMain.handle('usage:reset', () => {
    resetUsage()
    return getUsageSummary()
  })

  // ─── External Links ───
  ipcMain.on('open-external', (_event, url: string) => {
    if (url.startsWith('http://') || url.startsWith('https://')) {
      shell.openExternal(url)
    }
  })

  // ─── Permissions (macOS) ───
  // Returns 'granted' | 'denied' | 'restricted' | 'not-determined' | 'unknown'.
  ipcMain.handle('permissions:mic-status', () => {
    if (process.platform !== 'darwin') return 'granted'
    return systemPreferences.getMediaAccessStatus('microphone')
  })

  // Triggers the native prompt. Only prompts when status is 'not-determined';
  // if already denied, macOS resolves false WITHOUT prompting — caller should
  // then deep-link to the Microphone settings pane.
  ipcMain.handle('permissions:request-mic', async () => {
    if (process.platform !== 'darwin') return true
    try {
      return await systemPreferences.askForMediaAccess('microphone')
    } catch {
      return false
    }
  })

  ipcMain.on('permissions:open-mic-settings', () => {
    shell.openExternal('x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone')
  })

  ipcMain.on('permissions:open-accessibility-settings', () => {
    shell.openExternal('x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility')
  })

  // Keyboard settings — used to point users at "Press 🌐 / Fn key to: Do
  // Nothing", which frees the Fn key for Claw. The new System Settings URL
  // works on macOS 13+; the legacy preferences URL is the fallback.
  ipcMain.on('permissions:open-keyboard-settings', () => {
    shell.openExternal('x-apple.systempreferences:com.apple.Keyboard-Settings.extension').catch(() => {
      shell.openExternal('x-apple.systempreferences:com.apple.preference.keyboard')
    })
  })

  // Renderer asks the updater to apply the downloaded build now.
  ipcMain.on('updater:quit-and-install', () => quitAndInstall())

  // Widget renderer signals it has mounted and registered IPC listeners.
  // Gates showHUD() so the panel never appears blank on cold start.
  ipcMain.on('widget:ready', () => markHUDReady())

  // Whether the app is trusted for Accessibility (needed for global key
  // detection AND pasting at the cursor). Pass prompt=false to just check.
  ipcMain.handle('permissions:accessibility-status', () => {
    if (process.platform !== 'darwin') return true
    return systemPreferences.isTrustedAccessibilityClient(false)
  })

  // prompt=true surfaces the macOS "open Accessibility settings" system prompt
  // and adds the app to the list, so the user only has to flip the toggle.
  ipcMain.handle('permissions:request-accessibility', () => {
    if (process.platform !== 'darwin') return true
    return systemPreferences.isTrustedAccessibilityClient(true)
  })

  // Consolidated permission snapshot + request IPC for onboarding (A1).
  registerPermissionsIPC()
  registerPermissionHelperIPC()

  // On-demand brain liveness probe — onboarding's "warming up my brain" step
  // polls this every second (the pushed 'claw:health' only updates every 15s).
  ipcMain.handle('claw:health-check', () => clawHealthy())

  // Brain capability snapshot — core mode + claude CLI probe (onboarding disclosure).
  ipcMain.handle('brain:info', () => getBrainInfo())

  // Vault folder for Obsidian notes (~/.claw/config.yaml vault_path).
  ipcMain.handle('claw:get-vault-path', () => getVaultPath())
  ipcMain.handle('claw:set-vault-path', async (_event, vaultPath: string) => {
    if (typeof vaultPath !== 'string' || !vaultPath.trim()) {
      return { ok: false, error: 'empty path' }
    }
    try {
      setVaultPath(vaultPath.trim())
      const healthy = await restartBackend()
      return { ok: true, path: getVaultPath(), coreHealthy: healthy }
    } catch (e) {
      return { ok: false, error: e instanceof Error ? e.message : String(e) }
    }
  })
  ipcMain.handle('claw:pick-vault-folder', async () => {
    const win = BrowserWindow.getFocusedWindow() ?? BrowserWindow.getAllWindows()[0]
    const result = await dialog.showOpenDialog(win ?? undefined, {
      title: 'Choose your notes folder',
      properties: ['openDirectory', 'createDirectory'],
      defaultPath: getVaultPath(),
    })
    if (result.canceled || !result.filePaths[0]) return { ok: false, canceled: true }
    try {
      setVaultPath(result.filePaths[0])
      const healthy = await restartBackend()
      return { ok: true, path: getVaultPath(), coreHealthy: healthy }
    } catch (e) {
      return { ok: false, error: e instanceof Error ? e.message : String(e) }
    }
  })
}

// ─── Deep Link Protocol (claw://) ───
app.setAsDefaultProtocolClient('claw')

// macOS: handle deep link when app is already running — just surface the app.
app.on('open-url', (event, url) => {
  event.preventDefault()
  console.log('[main] Deep link received:', url.substring(0, 60))
  const mainWin = getMainWindow()
  if (mainWin) {
    mainWin.show()
    mainWin.focus()
  }
})

// SINGLE INSTANCE. Without this, two launches (a relaunch racing the LaunchAgent, a
// stray `open`) each spawn a full app + window — the "why am I seeing two windows" bug.
// The second instance quits immediately and just focuses the first.
if (!app.requestSingleInstanceLock()) {
  app.quit()
} else {
  app.on('second-instance', () => {
    const w = getMainWindow()
    if (w) { if (w.isMinimized()) w.restore(); w.show(); w.focus() }
  })
}

app.whenReady().then(() => {
  // ACCESSORY (menu-bar) app on macOS: Claw can NEVER become the active application, so
  // no window it shows — HUD, notch, buddy, or the main window — can steal keyboard focus
  // from the app you're typing in. This is the structural guarantee against "Claw pops up
  // and breaks my typing." The dock icon goes away; open Claw from the menu-bar icon or
  // Cmd+D (showMainWindow explicitly foregrounds it for those deliberate opens). Opt out
  // with settings.json `backgroundApp: false`.
  if (process.platform === 'darwin' && loadSettings().backgroundApp !== false) {
    try { app.setActivationPolicy('accessory') } catch { /* older Electron */ }
  }

  initDB()
  restoreSettings()
  createMainWindow()
  createWidgetWindow()
  // Buddy (cursor companion): registers 'buddy:set-state'/'buddy:toggle' IPC
  // and shows the window per the saved preference. Must run before createTray()
  // so the tray's "Show buddy" checkbox reads the right state.
  initBuddy()
  // Notch island: ambient status at the notch. Registers 'notch:*' IPC, rides the
  // same 'buddy:set-state' relay, and shows the window when presenceMode='notch'
  // (the default). Independent of the buddy — puppy and island coexist.
  initNotch()
  // Tutor overlay: registers 'overlay:highlight'/'overlay:clear' IPC; the
  // window itself is created lazily on the first highlight.
  initOverlay()
  createTray()
  // Fade the capsule + buddy out when the mouse goes still, back on movement.
  startAmbientIdle()

  // Init error logger with main window reference (must be after createMainWindow)
  initErrorLogger(getMainWindow)

  setupSessionPersistence()
  setupIPC()
  setupAutoUpdater()

  // Serve screenshots to the core BEFORE it boots. The detached core can't capture
  // its own screen (macOS won't lend a detached child the app's grant); this process
  // holds the grant, so it hands the core frames over loopback. Without this the
  // point + operator lanes are blind no matter how the OCR/vision is wired.
  startShotServer()

  // Boot the Python brain so Claw is one app (no separate ./scripts/claw.sh).
  startBackend().then((ok) => console.log('[main] backend ready:', ok))
    .catch((e) => console.error('[main] backend start failed:', e instanceof Error ? e.message : e))

  // Poll brain liveness and push it to the UI (Companion "brain offline" state).
  startClawHealthPolling()

  // Setup keyboard AFTER IPC so that a key listener crash doesn't block IPC registration
  try {
    setupKeyboard()
  } catch (err) {
    console.error('[main] setupKeyboard failed (app will still work, but hotkeys disabled):', err instanceof Error ? err.message : err)
  }

  // Global hotkey — start/stop the hands-free COMPANION conversation.
  // First press launches the continuous loop ("I'm listening"); next press (or saying
  // "that's all") ends it. Single-shot dictation still works on Fn/Caps/Right-Option.
  //
  // A globalShortcut is SYSTEM-WIDE: whatever is registered here stops reaching every
  // other app on the Mac. The default used to be Cmd+D, which silently ate
  // select-next-occurrence in VS Code, bookmark-page in Chrome and duplicate in Figma
  // — and every stolen press pulled Claw's window in front of whatever was being
  // typed in. Hence: a chord nobody else claims, `hotkey: "none"` to switch it off,
  // and a window that is RAISED BUT NEVER FOCUSED. The companion is hands-free; it
  // has no use for the keyboard, so it must not take the caret.
  try {
    const configured = process.env.CLAW_HOTKEY ?? (loadSettings().hotkey as string | undefined)
    const accel = (configured ?? 'Control+Alt+D').trim()
    if (!accel || accel.toLowerCase() === 'none') {
      console.log('[main] Global companion hotkey disabled by config')
    } else {
      const ok = globalShortcut.register(accel, () => {
        // toggle the in-window companion (renderer has mic permission)
        const win = getMainWindow()
        if (win) {
          // showInactive(), never show()/focus(): Claw comes forward, the caret stays
          // in the app the user is working in.
          win.showInactive()
          win.webContents.send('companion:toggle')
        }
        console.log(`[main] ${accel} → companion toggle (in-window)`)
      })
      console.log(`[main] Global hotkey ${accel} registered:`, ok)
      if (!ok) console.warn(`[main] ${accel} registration returned false (another app may own it)`)
    }
  } catch (err) {
    console.warn('[main] Failed to register global companion hotkey:', err instanceof Error ? err.message : err)
  }

  // Pre-download the on-device whisper model in the background so the cloud→local
  // fallback (and no-key mode) is ready when needed. The server is NOT started
  // here — it starts lazily on the first transcription and idle-shuts-down after.
  if (whisperManager.isBinaryReady() && !whisperManager.isModelReady()) {
    console.log('[main] Pre-downloading on-device model for fallback...')
    whisperManager.downloadModel((progress) => {
      if (progress % 25 === 0 || progress === 100) console.log(`[main] On-device model download: ${progress}%`)
    }).catch((err) => {
      console.warn('[main] On-device model pre-download failed (will retry on demand):', err instanceof Error ? err.message : err)
    })
  }

  // Dev-selected local providers (gated): start their servers eagerly.
  if (features.localModels) {
    if (sessionManager.getSTTProvider() === 'faster-whisper' && fasterWhisperManager.isReady()) {
      fasterWhisperManager.startServer().catch((err) => console.warn('[main] faster-whisper server start failed:', err instanceof Error ? err.message : err))
    }
    if (sessionManager.getLLMProvider() === 'local-llm' && localLLMManager.isModelReady() && localLLMManager.isBinaryReady()) {
      localLLMManager.startServer().catch((err) => console.warn('[main] local LLM server start failed:', err instanceof Error ? err.message : err))
    }
  }

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createMainWindow()
      createWidgetWindow()
    }
  })
})

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit()
  }
})

app.on('before-quit', () => {
  stopBackend()
  keyboardManager.stop()
  whisperManager.stopServer()
  fasterWhisperManager.stopServer()
  localLLMManager.stopServer()
  stopClawHealthPolling()
  stopAmbientIdle()
  stopBuddy()
  stopNotch()
  destroyOverlay()
  // Unregister any remaining global shortcuts
  globalShortcut.unregisterAll()
  closeDB()
})
