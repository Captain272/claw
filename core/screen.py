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

# Claw's OWN GUI process, by bundle id and by name. When "what's on my screen" is
# asked, Claw's window is frontmost — the act of asking makes Claw the thing on
# screen — and an Electron app exposes almost nothing but its three chrome
# buttons. Reading that back ("I see close, zoom and minimise") is useless and
# looks broken. So Claw skips itself and reports the app BEHIND it.
_SELF_BUNDLE_IDS = {"com.hamhey.claw"}
_SELF_NAMES = {"claw", "electron"}   # dev checkout runs as bare "Electron"


def _is_self(app):
    if not app:
        return False
    return (str(app.get("bundle_id", "")).lower() in _SELF_BUNDLE_IDS
            or str(app.get("name", "")).strip().lower() in _SELF_NAMES)


def _frontmost_raw():
    """NSWorkspace's frontmost app as {name, bundle_id, pid}, or None. No skip."""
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


def _frontmost_via_cg():
    """The topmost ordinary window that isn't Claw's, from CGWindowList z-order.

    This is the LIVE source, and the reason the whole function exists. In the
    packaged app the core is a DETACHED subprocess with no Cocoa run loop, and in
    that state NSWorkspace.frontmostApplication() FREEZES at whatever was frontmost
    when the core launched — so `_frontmost_raw()` returned "Cursor" forever, no
    matter what the user switched to, and the AX read of that frozen pid still
    worked, which made it look live while being completely stuck. CGWindowList is
    a direct window-server query: it stays live in a detached process, and it needs
    no Accessibility (owner/bounds/layer are free; only titles are gated).

    Front-to-back, first ordinary non-Claw window wins — which is exactly
    "frontmost app, skipping Claw" in one pass.
    """
    try:
        import Quartz
    except Exception:
        return None
    try:
        infos = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly
            | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []
    except Exception:
        return None
    for info in infos:  # front-to-back
        # layer 0 == an ordinary app window; the buddy/notch/overlay and the menu
        # bar/Dock sit on higher layers and are skipped.
        if int(info.get("kCGWindowLayer", 1)) != 0:
            continue
        name = str(info.get("kCGWindowOwnerName") or "")
        pid = int(info.get("kCGWindowOwnerPID", -1))
        if not name or name.strip().lower() in _SELF_NAMES:
            continue
        # a real, sizeable window (skip 1px helper/status windows)
        b = info.get("kCGWindowBounds") or {}
        if float(b.get("Height", 0)) < 40 or float(b.get("Width", 0)) < 40:
            continue
        return {"name": name, "bundle_id": "", "pid": pid}
    return None


# kept as an alias — the tests and older call sites name it this
_app_behind_self = _frontmost_via_cg


def active_app():
    """
    The app the user is actually looking at: {name, bundle_id, pid}, or None.

    LIVE window-server read FIRST (CGWindowList) — because NSWorkspace freezes in
    the detached packaged core (see _frontmost_via_cg). NSWorkspace is only a
    fallback, and only trusted when it is NOT Claw: a frozen "Claw" reading is
    meaningless, but a frozen non-Claw one at least names a real app.

    Either way Claw is skipped — asking Claw about your screen brings Claw to the
    front, and reporting its own three chrome buttons is useless.
    """
    live = _frontmost_via_cg()
    if live is not None:
        return live
    # CGWindowList gave nothing (Quartz missing, or a bare desktop). Fall back to
    # NSWorkspace, but never report a frozen "Claw" — resolve behind it if we can.
    app = _frontmost_raw()
    if app is None:
        return None
    if _is_self(app):
        return None          # only Claw is up, and CG saw nothing real behind it
    return app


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


# ── form fields (core/autofill.py) ────────────────────────────────────────────
#
# ui_elements() above is built for POINTING: its `label` is "the best human name
# for this thing", and it happily falls back to AXValue to get one. That is
# exactly wrong for a form, twice over:
#
#   * A field's VALUE is not its NAME. An empty "Email" box whose AXValue is ""
#     falls through to the placeholder and reads fine — but the moment Claw types
#     into it, ui_elements() starts calling that field "ada@example.com". The
#     label we matched on would change identity under us mid-fill.
#   * Read-back needs BOTH, separately: the label to know which key it is, the
#     value to check what we actually typed.
#
# So form fields get their own reader, which keeps label and value strictly apart
# and additionally hands back the LIVE AXUIElement (`_el`). That handle is what
# makes verification a closed loop: after typing we re-read AXValue straight off
# the element we typed into — no second tree walk, no re-matching by coordinates,
# no chance of confirming the wrong box.

_INPUT_ROLES = {
    "AXTextField", "AXTextArea", "AXSecureTextField", "AXSearchField",
    "AXComboBox", "AXPopUpButton", "AXCheckBox", "AXRadioButton",
}
SECURE_ROLES = {"AXSecureTextField"}


def _field_label(el):
    """
    The NAME of a field — never its contents.

    AXValue is deliberately not consulted (see the note above). AXTitleUIElement
    is: on the web that's the <label> element, which is often the only place the
    human-visible "Mobile No." string actually lives.
    """
    for attr in ("AXTitle", "AXDescription"):
        s = _ax_str(el, attr)
        if s and len(s) <= 120:
            return s
    title_el = _ax_attr(el, "AXTitleUIElement")
    if title_el is not None:
        for attr in ("AXValue", "AXTitle", "AXDescription"):
            s = _ax_str(title_el, attr)
            if s and len(s) <= 120:
                return s
    for attr in ("AXPlaceholderValue", "AXHelp"):
        s = _ax_str(el, attr)
        if s and len(s) <= 120:
            return s
    return ""


def focused_element(pid=None):
    """
    The element that currently has KEYBOARD FOCUS, or None.

    This is the safety interlock for typing. A click that silently fails to focus
    (page still settling, element moved, overlay swallowed it) leaves the keystrokes
    to land wherever focus happens to be — another field, another app, a chat box.
    For a password or a PAN that is not a failed fill, it's a disclosure. So
    autofill.py confirms the intended field is focused BEFORE it types a character.
    """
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
    return _ax_attr(el, "AXFocusedUIElement")


def is_focused(target):
    """True when `target` (an element dict from input_fields) currently holds focus.
    Identity is by ROLE + FRAME: the AXUIElement handle can be re-vended as a
    different object for the same control, so comparing handles gives false
    negatives, while role+frame pins the actual box on screen."""
    try:
        el = focused_element()
        if el is None:
            return False
        if _ax_str(el, "AXRole") != target.get("role"):
            return False
        frame = _ax_frame(el)
        if not frame:
            return False
        return (abs(frame[0] - target["x"]) <= 3 and abs(frame[1] - target["y"]) <= 3
                and abs(frame[2] - target["w"]) <= 3 and abs(frame[3] - target["h"]) <= 3)
    except Exception:
        return False


def element_value(el):
    """
    The live contents of a field, read straight from the element. '' when empty,
    None when unreadable (element went stale, or it's a secure field macOS won't
    expose). This is the read-back half of the fill loop.
    """
    if el is None:
        return None
    v = _ax_attr(el, "AXValue")
    if v is None:
        return None
    try:
        return str(v)
    except Exception:
        return None


def _web_area(root, deadline, budget=400):
    """
    The AXWebArea inside a browser window — i.e. THE PAGE, without the browser
    wrapped around it.

    Without this, a form scan in Safari also returns the URL bar (an AXTextField
    helpfully labelled "smart search field") and the tab strip. Both are fillable
    controls by every test that matters, and the URL bar is the single worst place
    on the machine to type someone's PAN into. Scope beats filtering: rather than
    blacklist chrome by label, we simply never leave the page.

    None for a native app (no web area) -> the caller walks the whole window.
    """
    seen, queue = 0, [(root, 0)]
    while queue and seen < budget:
        if time.monotonic() > deadline:
            return None
        el, depth = queue.pop(0)
        seen += 1
        if depth > 0 and _ax_str(el, "AXRole") == "AXWebArea":
            return el
        if depth > 8:
            continue
        for child in (_ax_attr(el, "AXChildren") or []):
            queue.append((child, depth + 1))
    return None


def input_fields(window=None, max_n=None):
    """
    Every fillable control in the focused window:
      [{role, label, placeholder, value, secure, x, y, w, h, _el}]

    `label`  — what the field is CALLED ("Mobile No."), never what it contains.
    `value`  — what it currently contains ('' = empty; None = unreadable/secure).
    `_el`    — the live AXUIElement, so autofill can re-read THIS field after
               typing into it instead of hunting for it again.
    x/y      — TOP-LEFT in screen points (same space as ui_elements()).

    [] — never raises — when Accessibility is off or the app has no AX tree
    (Electron shells expose nothing; that's a browser-or-native-app job).
    """
    try:
        max_n = int(max_n or config.get("autofill_max_fields", 40))
        # A browser buries a form input 20+ groups deep — the pointer lane's depth
        # of 12 finds nothing on a real web form. Its own budget, and a longer
        # deadline: this runs on an explicit "fill this form", not a voice Q&A.
        depth_cap = int(config.get("autofill_ax_depth", 40))
        deadline = time.monotonic() + float(config.get("autofill_ax_timeout", 4.0))
        win = window if window is not None else _focused_window()
        if win is None:
            return []
        wframe = _ax_frame(win)
        # In a browser, scan the PAGE, not the browser: the URL bar is an
        # AXTextField too, and it must never be a fill target.
        root = _web_area(win, deadline) or win

        out, seen = [], 0
        queue = [(root, 0)]
        node_budget = int(config.get("autofill_ax_nodes", 4000))
        while queue and len(out) < max_n and seen < node_budget:
            if time.monotonic() > deadline:
                break
            el, depth = queue.pop(0)
            seen += 1
            if depth > depth_cap:
                continue
            if depth > 0:
                role = _ax_str(el, "AXRole")
                if role in _INPUT_ROLES:
                    frame = _ax_frame(el)
                    if frame and frame[2] >= 4 and frame[3] >= 4 and (
                            not wframe or _intersects(frame, wframe)):
                        secure = role in SECURE_ROLES
                        out.append({
                            "role": role,
                            "label": _field_label(el),
                            "placeholder": _ax_str(el, "AXPlaceholderValue"),
                            "value": None if secure else (element_value(el) or ""),
                            "secure": secure,
                            "x": round(frame[0]), "y": round(frame[1]),
                            "w": round(frame[2]), "h": round(frame[3]),
                            "_el": el,
                        })
                elif role in _SKIP_ROLES:
                    continue
            children = _ax_attr(el, "AXChildren")
            if children:
                for child in children:
                    queue.append((child, depth + 1))
        # top-to-bottom, left-to-right: the order a human fills a form in
        out.sort(key=lambda f: (f["y"], f["x"]))
        return out[:max_n]
    except Exception:
        return []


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
