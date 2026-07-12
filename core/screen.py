"""
OS-grounded screen awareness — what app/window/URL the user is actually on, and
where the real UI elements are.

Before this, Claw only ever *looked at pixels*: one screenshot -> a vision model ->
a guessed [POINT:x,y]. It had no idea which app was frontmost, what the window was
called, or what URL was open, and its "targets" were pixel guesses with no size.

This module reads the OS instead:
  * NSWorkspace.frontmostApplication  -> the active app (name, bundle id, pid)
  * Accessibility API (AXUIElement)   -> the focused window's title/bounds and the
                                         real frames of its interactive elements
  * AppleScript (osascript)           -> the active tab URL when a browser is front

Vision stays in the loop (canvas UIs, images, non-native apps have no useful AX
tree) — AX is the *grounding*, not a replacement. `pointer.locate_targets()` tries
AX first and falls back to the vision model.

Coordinate space: everything here is in SCREEN POINTS with a TOP-LEFT origin —
the same space the mouse-controller helper clicks in and the Electron overlay
positions in. (AX already uses top-left/flipped coords, unlike NSScreen.)

Permissions:
  * Accessibility  — required for window title/bounds and ui_elements(). Already
                     part of onboarding. Not trusted -> ui_elements() returns [].
  * Automation     — required for browser_url() (osascript talking to the browser).
                     Denied/unprompted -> None, and that browser goes into a COOLDOWN
                     (not a permanent block) so a denied user is never nagged or
                     stalled every turn, while granting it later just starts working.

Repo rule (fail soft): nothing in this module may raise into a voice turn. Every
public function is wrapped and returns an empty/None value on any failure.
"""
import functools
import re
import subprocess
import time

from . import config

# ── lazy pyobjc import ────────────────────────────────────────────────────────
# Imported at call time (not module import) so `core` still imports on a machine
# without pyobjc — the screen lane just degrades to pixels-only.


@functools.lru_cache(maxsize=1)
def _frameworks():
    """(AppKit, ApplicationServices) or (None, None) when pyobjc is unavailable."""
    try:
        import AppKit
        import ApplicationServices
        return AppKit, ApplicationServices
    except Exception:
        return None, None


def trusted():
    """True when the process holds macOS Accessibility permission."""
    _, AS = _frameworks()
    if AS is None:
        return False
    try:
        return bool(AS.AXIsProcessTrusted())
    except Exception:
        return False


# ── active app ────────────────────────────────────────────────────────────────

def active_app():
    """
    The frontmost application: {name, bundle_id, pid}, or None.
    Needs no permission — NSWorkspace is free to read.
    """
    AppKit, _ = _frameworks()
    if AppKit is None:
        return None
    try:
        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return None
        return {
            "name": str(app.localizedName() or ""),
            "bundle_id": str(app.bundleIdentifier() or ""),
            "pid": int(app.processIdentifier()),
        }
    except Exception:
        return None


# ── AX plumbing ───────────────────────────────────────────────────────────────

def _ax_attr(element, name):
    """One AX attribute, or None. (AXError != 0 -> attribute absent/denied.)"""
    _, AS = _frameworks()
    try:
        err, value = AS.AXUIElementCopyAttributeValue(element, name, None)
        return value if err == 0 else None
    except Exception:
        return None


def _ax_str(element, name):
    """An AX attribute coerced to a clean one-line string ('' when absent)."""
    v = _ax_attr(element, name)
    if v is None:
        return ""
    try:
        s = str(v)
    except Exception:
        return ""
    return re.sub(r"\s+", " ", s).strip()


def _ax_point(value):
    _, AS = _frameworks()
    try:
        ok, pt = AS.AXValueGetValue(value, AS.kAXValueCGPointType, None)
        return (float(pt.x), float(pt.y)) if ok else None
    except Exception:
        return None


def _ax_size(value):
    _, AS = _frameworks()
    try:
        ok, sz = AS.AXValueGetValue(value, AS.kAXValueCGSizeType, None)
        return (float(sz.width), float(sz.height)) if ok else None
    except Exception:
        return None


def _ax_frame(element):
    """(x, y, w, h) in screen points (top-left origin), or None."""
    pos, size = _ax_attr(element, "AXPosition"), _ax_attr(element, "AXSize")
    if pos is None or size is None:
        return None
    p, s = _ax_point(pos), _ax_size(size)
    if not p or not s:
        return None
    return (p[0], p[1], s[0], s[1])


def _app_element(pid):
    """AXUIElement for a pid, with a short messaging timeout so a hung/beachballed
    app can never stall a voice turn."""
    _, AS = _frameworks()
    if AS is None:
        return None
    try:
        el = AS.AXUIElementCreateApplication(pid)
        try:
            AS.AXUIElementSetMessagingTimeout(
                el, float(config.get("screen_ax_timeout", 1.5)))
        except Exception:
            pass  # older pyobjc — the deadline check in _walk() still bounds us
        return el
    except Exception:
        return None


def _focused_window(pid=None):
    """The frontmost app's focused-window AXUIElement, or None."""
    if not trusted():
        return None
    if pid is None:
        app = active_app()
        if not app:
            return None
        pid = app["pid"]
    el = _app_element(pid)
    if el is None:
        return None
    # AXFocusedWindow is the right answer; AXMainWindow covers apps that report no
    # focused window (menu-extra apps, some Electron shells).
    return _ax_attr(el, "AXFocusedWindow") or _ax_attr(el, "AXMainWindow")


def active_window():
    """
    The frontmost window: {title, bounds: {x, y, w, h}} in screen points, or None.
    Needs Accessibility; falls back to CGWindowList (title + bounds, no AX needed)
    when AX is untrusted or the app exposes no window element.
    """
    try:
        win = _focused_window()
        if win is not None:
            title = _ax_str(win, "AXTitle")
            frame = _ax_frame(win)
            if title or frame:
                out = {"title": title}
                if frame:
                    out["bounds"] = {"x": round(frame[0]), "y": round(frame[1]),
                                     "w": round(frame[2]), "h": round(frame[3])}
                return out
        return _cg_window()
    except Exception:
        return None


def _cg_window():
    """CGWindowList fallback — the frontmost on-screen window of the active app.
    Works without Accessibility (Screen Recording gates the *title*, which Claw
    already has), so context survives an AX permission gap."""
    try:
        import Quartz
    except Exception:
        return None
    app = active_app()
    if not app:
        return None
    try:
        infos = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly
            | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []
        for info in infos:  # front-to-back order
            if int(info.get("kCGWindowOwnerPID", -1)) != app["pid"]:
                continue
            if int(info.get("kCGWindowLayer", 0)) != 0:  # skip menus/panels
                continue
            b = info.get("kCGWindowBounds") or {}
            out = {"title": re.sub(r"\s+", " ", str(info.get("kCGWindowName") or "")).strip()}
            if b:
                out["bounds"] = {"x": round(b.get("X", 0)), "y": round(b.get("Y", 0)),
                                 "w": round(b.get("Width", 0)), "h": round(b.get("Height", 0))}
            return out
    except Exception:
        return None
    return None


# ── browser URL (AppleScript / Automation permission) ─────────────────────────

# bundle id -> the AppleScript application name. Chromium-family browsers all
# answer `URL of active tab of front window`; Safari uses `URL of front document`.
_CHROMIUM = {
    "com.google.chrome": "Google Chrome",
    "com.google.chrome.beta": "Google Chrome Beta",
    "com.google.chrome.canary": "Google Chrome Canary",
    "com.brave.browser": "Brave Browser",
    "com.brave.browser.beta": "Brave Browser Beta",
    "com.brave.browser.nightly": "Brave Browser Nightly",
    "com.microsoft.edgemac": "Microsoft Edge",
    "com.vivaldi.vivaldi": "Vivaldi",
    "com.operasoftware.opera": "Opera",
    "company.thebrowser.browser": "Arc",   # Arc speaks the Chromium dialect
    "company.thebrowser.dia": "Dia",
}
_WEBKIT = {
    "com.apple.safari": "Safari",
    "com.apple.safaritechnologypreview": "Safari Technology Preview",
}

# A failed URL probe costs ~2s of a voice turn, so failures put the browser in a
# COOLDOWN rather than nagging every turn. Cooldown, never a permanent block: the
# very first probe is exactly when macOS shows the Automation TCC prompt, and that
# in-flight prompt makes osascript fail — permanently blocking there would leave a
# user who *granted* permission stuck at "no URL" until they restarted Claw.
#   * transient failure (prompt on screen, no front window, timeout) -> short retry
#   * hard denial (errAEEventNotPermitted -1743 / "not authorized")  -> long retry
# Both eventually re-probe, so granting permission later just starts working.
_URL_COOLDOWN = {}                # bundle id -> monotonic ts before which we skip
_URL_RETRY_SOFT = 60.0            # seconds — transient failure
_URL_RETRY_DENIED = 900.0         # seconds — user (or TCC) said no
_DENIED_RE = re.compile(r"-1743|not (allowed|authori[sz]ed)", re.I)


def is_browser(bundle_id):
    b = (bundle_id or "").lower()
    return b in _CHROMIUM or b in _WEBKIT


def _url_failed(bid, stderr=""):
    """Put a browser's URL probe in cooldown — longer when we were flatly denied."""
    wait = _URL_RETRY_DENIED if _DENIED_RE.search(stderr or "") else _URL_RETRY_SOFT
    _URL_COOLDOWN[bid] = time.monotonic() + wait


def browser_url(app=None):
    """
    The active tab's URL when the frontmost app is a browser, else None.
    Requires Automation permission (System Settings > Privacy & Security >
    Automation). Fails soft, and a failure puts that browser in cooldown (see
    above) so a denied user is never nagged or stalled on every turn — while a
    user who grants permission recovers on the next probe, with no restart.
    """
    bid = ""
    try:
        app = app or active_app()
        if not app:
            return None
        bid = (app.get("bundle_id") or "").lower()
        if time.monotonic() < _URL_COOLDOWN.get(bid, 0):
            return None
        if bid in _CHROMIUM:
            script = (f'tell application "{_CHROMIUM[bid]}" to get URL of '
                      f'active tab of front window')
        elif bid in _WEBKIT:
            script = f'tell application "{_WEBKIT[bid]}" to get URL of front document'
        else:
            return None
        out = subprocess.run(
            ["osascript", "-e", script], capture_output=True, text=True,
            timeout=float(config.get("screen_url_timeout", 2.0) or 2.0))
        url = (out.stdout or "").strip()
        if out.returncode != 0 or not url.startswith(("http://", "https://", "file://")):
            _url_failed(bid, out.stderr)
            return None
        _URL_COOLDOWN.pop(bid, None)   # a good read clears the cooldown
        return url
    except Exception:
        if bid:
            _url_failed(bid)
        return None


# ── AX element tree ───────────────────────────────────────────────────────────

# Roles worth pointing at. Everything else (groups, static text, scroll areas,
# splitters) is structure, not a target.
_ACTIONABLE = {
    "AXButton", "AXLink", "AXTextField", "AXTextArea", "AXSecureTextField",
    "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton", "AXMenuItem",
    "AXMenuBarItem", "AXComboBox", "AXTab", "AXTabButton", "AXSlider",
    "AXStepper", "AXDisclosureTriangle", "AXToolbarButton", "AXSearchField",
    "AXIncrementor", "AXSwitch", "AXCell", "AXRow",
}
# Containers we still descend into even though they're not targets themselves.
_SKIP_ROLES = {"AXUnknown"}


def _label_of(el):
    """Best human label for an element: title > description > value > help > placeholder."""
    for attr in ("AXTitle", "AXDescription", "AXValue", "AXHelp",
                 "AXPlaceholderValue", "AXRoleDescription"):
        s = _ax_str(el, attr)
        if s and len(s) <= 120:
            return s
    return ""


def ui_elements(max_n=None, window=None):
    """
    Interactive elements of the frontmost window:
      [{role, label, x, y, w, h}]  — x/y is the element's TOP-LEFT, in screen points.

    Walks the AX tree breadth-first from AXFocusedWindow, keeping actionable roles
    with a real (visible, non-zero) frame. Bounded three ways so a huge or wedged
    app can never stall a voice turn: node budget, depth cap, and a wall-clock
    deadline (config: screen_max_elements / screen_ax_depth / screen_ax_timeout).

    Returns [] — never raises — when Accessibility isn't granted or the app has no
    usable AX tree (canvas apps, some Electron shells). That's the signal for
    pointer.py to fall back to the vision model.
    """
    try:
        max_n = int(max_n or config.get("screen_max_elements", 60))
        depth_cap = int(config.get("screen_ax_depth", 12))
        deadline = time.monotonic() + float(config.get("screen_ax_timeout", 1.5))
        win = window if window is not None else _focused_window()
        if win is None:
            return []
        wframe = _ax_frame(win)

        out, seen = [], 0
        queue = [(win, 0)]
        node_budget = int(config.get("screen_ax_nodes", 1200))
        while queue and len(out) < max_n and seen < node_budget:
            if time.monotonic() > deadline:
                break
            el, depth = queue.pop(0)
            seen += 1
            if depth > depth_cap:
                continue

            if depth > 0:  # the window itself is not a target
                role = _ax_str(el, "AXRole")
                if role in _ACTIONABLE:
                    frame = _ax_frame(el)
                    if frame and frame[2] >= 4 and frame[3] >= 4:
                        # off-window / offscreen elements are scrolled out of view
                        if not wframe or _intersects(frame, wframe):
                            label = _label_of(el)
                            if label:
                                out.append({
                                    "role": role, "label": label,
                                    "x": round(frame[0]), "y": round(frame[1]),
                                    "w": round(frame[2]), "h": round(frame[3]),
                                })
                elif role in _SKIP_ROLES:
                    continue

            children = _ax_attr(el, "AXChildren")
            if children:
                for child in children:
                    queue.append((child, depth + 1))
        return out[:max_n]
    except Exception:
        return []


def _intersects(a, b):
    """Rect overlap test — (x, y, w, h) tuples."""
    return not (a[0] + a[2] <= b[0] or a[0] >= b[0] + b[2] or
                a[1] + a[3] <= b[1] or a[1] >= b[1] + b[3])


# ── the grounded context line ─────────────────────────────────────────────────

def context_line():
    """
    One short line naming what the user is actually looking at, e.g.
      Active: Google Chrome — "PR #42 · repo" — https://github.com/x/y
    Empty string when nothing is knowable (never raises).
    """
    try:
        app = active_app()
        if not app or not app.get("name"):
            return ""
        parts = [f"Active: {app['name']}"]
        win = active_window()
        title = (win or {}).get("title") or ""
        if title and title != app["name"]:
            parts.append(f'"{title}"')
        url = browser_url(app)
        if url:
            parts.append(url)
        return " — ".join(parts)
    except Exception:
        return ""


def snapshot(max_elements=None):
    """Everything at once: {line, app, window, url, elements}. Never raises."""
    try:
        app = active_app() or {}
        win = active_window() or {}
        url = browser_url(app) if app else None
        els = ui_elements(max_elements) if config.get("screen_ax_elements", True) else []
        return {"line": context_line(), "app": app, "window": win, "url": url,
                "elements": els}
    except Exception:
        return {"line": "", "app": {}, "window": {}, "url": None, "elements": []}


def prompt_block(max_elements=None, elements=None):
    """
    The OS-grounded block prepended to the screen/guide/point system prompts, so
    the model KNOWS the app/URL instead of squinting at pixels for it.

    Returns "" when nothing is knowable — callers can concatenate unconditionally.
    """
    try:
        if not config.get("screen_context", True):
            return ""
        line = context_line()
        if not line:
            return ""
        block = "=== WHAT'S ON SCREEN (read from macOS, authoritative) ===\n" + line
        cap = int(max_elements or config.get("screen_prompt_elements", 24))
        els = elements if elements is not None else ui_elements(cap)
        if els:
            listed = "\n".join(
                f"- {e['role'].removeprefix('AX')}: {e['label']}" for e in els[:cap])
            block += ("\n\nInteractive elements in the focused window "
                      "(from the Accessibility API — these are the REAL controls):\n"
                      + listed)
        block += (
            "\n\nThis is what you can SEE. Prefer it over the screenshot when they "
            "disagree, and use it to name the app, the site and the exact controls."
            "\n\nNEVER mention this text, a 'context block', a 'system prompt', "
            "a 'screenshot' or any other machinery — he can't see any of it and it "
            "makes you sound like a form letter. Just look and tell him. If you "
            "genuinely can't see enough (say, the app exposes nothing and there's no "
            "picture), name what you CAN see and ask for what you'd need in plain "
            "words — not in the vocabulary of your own plumbing.")
        return block
    except Exception:
        return ""


if __name__ == "__main__":
    # quick check:  .venv/bin/python -m core.screen
    import json
    print("accessibility trusted:", trusted())
    snap = snapshot()
    print("context_line:", snap["line"] or "(none)")
    print("app:", snap["app"])
    print("window:", snap["window"])
    print("url:", snap["url"])
    print(f"elements: {len(snap['elements'])}")
    for e in snap["elements"][:10]:
        print("  ", json.dumps(e))
