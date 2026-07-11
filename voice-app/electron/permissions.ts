// macOS permission helpers for the onboarding flow (REVAMP Phase A1).
//
// One snapshot IPC ('permissions:status') returns every permission the app
// needs, and one action IPC ('permissions:request' {which}) triggers the
// native prompt (mic, accessibility) or deep-links to the right System
// Settings pane (screen recording — macOS has no programmatic prompt for it).
// The renderer polls 'permissions:status' (~1s) so each onboarding step's
// Continue button flips on the moment the user grants access.
//
// Screen Recording quirk: opening System Settings alone does NOT put Claw in
// the list. We must attempt a capture first (desktopCapturer) so TCC registers
// the app, THEN open the pane — and show the HeyClicky-style drag helper so
// the user can still drop Claw.app into the list if needed.

import { desktopCapturer, ipcMain, shell, systemPreferences } from 'electron'
import {
  dismissHelperIfGranted,
  hidePermissionHelper,
  showPermissionHelper,
} from './permissionHelper'

export type MediaStatus = 'not-determined' | 'granted' | 'denied' | 'restricted' | 'unknown'

export interface PermissionsStatus {
  mic: MediaStatus
  screen: MediaStatus
  accessibility: boolean
}

export type PermissionKind = 'mic' | 'screen' | 'accessibility'

const SCREEN_SETTINGS_URL =
  'x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture'
const A11Y_SETTINGS_URL =
  'x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility'

/**
 * Touch ScreenCaptureKit / desktopCapturer so macOS adds this app to the
 * Screen Recording privacy list. Without this, System Settings shows an empty
 * list (or other apps only) and the user has nothing to toggle.
 */
async function registerScreenCaptureTCC(): Promise<void> {
  try {
    // Short timeout — getSources can hang on some Electron/macOS combos until
    // the user flips the toggle; we only need the side-effect of registration.
    await Promise.race([
      desktopCapturer.getSources({ types: ['screen'], thumbnailSize: { width: 1, height: 1 } }),
      new Promise<void>((resolve) => setTimeout(resolve, 1500)),
    ])
  } catch {
    /* denied / not yet granted — still registered in the list */
  }
}

/** Snapshot of all permission states. Non-macOS platforms report granted. */
export function getPermissionsStatus(): PermissionsStatus {
  if (process.platform !== 'darwin') {
    return { mic: 'granted', screen: 'granted', accessibility: true }
  }
  return {
    mic: systemPreferences.getMediaAccessStatus('microphone') as MediaStatus,
    screen: systemPreferences.getMediaAccessStatus('screen') as MediaStatus,
    // prompt=false: just check — never surfaces the system dialog.
    accessibility: systemPreferences.isTrustedAccessibilityClient(false),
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
    case 'mic': {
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
    }
    case 'screen': {
      // 1) Register with TCC so Claw appears in the list
      await registerScreenCaptureTCC()
      // 2) Open the pane + floating drag helper (HeyClicky pattern)
      shell.openExternal(SCREEN_SETTINGS_URL)
      void showPermissionHelper('screen')
      return systemPreferences.getMediaAccessStatus('screen') === 'granted'
    }
    case 'accessibility': {
      // prompt=true adds the app to the Accessibility list when possible.
      const trusted = systemPreferences.isTrustedAccessibilityClient(true)
      if (!trusted) {
        shell.openExternal(A11Y_SETTINGS_URL)
        void showPermissionHelper('accessibility')
      } else {
        hidePermissionHelper()
      }
      return trusted
    }
  }
}

/** Register the consolidated permissions IPC. Called once from main.ts. */
export function registerPermissionsIPC(): void {
  ipcMain.handle('permissions:status', () => {
    const status = getPermissionsStatus()
    dismissHelperIfGranted(status)
    return status
  })
  ipcMain.handle('permissions:request', (_event, which: PermissionKind) =>
    requestPermission(which)
  )
}
