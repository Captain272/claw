// macOS permission helpers for the onboarding flow (REVAMP Phase A1).
//
// One snapshot IPC ('permissions:status') returns every permission the app
// needs, and one action IPC ('permissions:request' {which}) triggers the
// native prompt (mic, accessibility) or deep-links to the right System
// Settings pane (screen recording — macOS has no programmatic prompt for it).
// The renderer polls 'permissions:status' (~1s) so each onboarding step's
// Continue button flips on the moment the user grants access.
//
// The older single-purpose channels in main.ts ('permissions:mic-status',
// 'permissions:request-mic', …) are kept for Settings; this module is the
// consolidated surface the onboarding uses.

import { ipcMain, shell, systemPreferences } from 'electron'

export type MediaStatus = 'not-determined' | 'granted' | 'denied' | 'restricted' | 'unknown'

export interface PermissionsStatus {
  mic: MediaStatus
  screen: MediaStatus
  accessibility: boolean
}

export type PermissionKind = 'mic' | 'screen' | 'accessibility'

const SCREEN_SETTINGS_URL =
  'x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture'

/** Snapshot of all permission states. Non-macOS platforms report granted. */
export function getPermissionsStatus(): PermissionsStatus {
  if (process.platform !== 'darwin') {
    return { mic: 'granted', screen: 'granted', accessibility: true }
  }
  return {
    mic: systemPreferences.getMediaAccessStatus('microphone') as MediaStatus,
    screen: systemPreferences.getMediaAccessStatus('screen') as MediaStatus,
    // prompt=false: just check — never surfaces the system dialog.
    accessibility: systemPreferences.isTrustedAccessibilityClient(false)
  }
}

/**
 * Kick off the grant flow for one permission. Returns whether it is granted
 * right now — for screen/accessibility the user finishes in System Settings,
 * so the renderer keeps polling 'permissions:status' for the flip.
 */
export async function requestPermission(which: PermissionKind): Promise<boolean> {
  if (process.platform !== 'darwin') return true
  switch (which) {
    case 'mic':
      // Native prompt only fires while 'not-determined'; if previously denied
      // it resolves false without prompting — deep-link so the user can fix it.
      try {
        const granted = await systemPreferences.askForMediaAccess('microphone')
        if (granted) return true
      } catch {
        /* fall through to settings deep-link */
      }
      if (systemPreferences.getMediaAccessStatus('microphone') !== 'not-determined') {
        shell.openExternal(
          'x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone'
        )
      }
      return systemPreferences.getMediaAccessStatus('microphone') === 'granted'
    case 'screen':
      // No programmatic prompt exists for Screen Recording — open the pane.
      shell.openExternal(SCREEN_SETTINGS_URL)
      return systemPreferences.getMediaAccessStatus('screen') === 'granted'
    case 'accessibility':
      // prompt=true adds the app to the Accessibility list and surfaces the
      // system "open settings" dialog; the user just flips the toggle.
      return systemPreferences.isTrustedAccessibilityClient(true)
  }
}

/** Register the consolidated permissions IPC. Called once from main.ts. */
export function registerPermissionsIPC(): void {
  ipcMain.handle('permissions:status', () => getPermissionsStatus())
  ipcMain.handle('permissions:request', (_event, which: PermissionKind) =>
    requestPermission(which)
  )
}
