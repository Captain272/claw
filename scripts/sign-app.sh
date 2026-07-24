#!/usr/bin/env bash
# Sign the packaged Claw.app with the STABLE local identity so the macOS Screen
# Recording grant survives every rebuild (TCC binds to the signing identity, not the
# per-build hash). Run after any change to the .app bundle — a code change OR a
# core-dist swap, both of which invalidate the signature and make macOS refuse the
# screen grant until re-signed.
set -euo pipefail
APP="${1:-voice-app/release/mac-arm64/Claw.app}"
ID="${CLAW_SIGN_ID:-Claw Local Code Signing}"
codesign --force --deep --sign "$ID" --identifier com.hamhey.claw "$APP"
codesign --verify --deep --strict "$APP" && echo "[sign] valid: $APP ($ID)"
