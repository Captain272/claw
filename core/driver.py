"""
Background input via cua-driver (trycua/cua, MIT) — Claw's hands.

The old executor (Swift mouse-controller + CGEvents) moved the REAL cursor and needed
the target frontmost: it hijacked the machine while it worked. cua-driver posts input
PID-SCOPED in the BACKGROUND — your cursor never moves, focus never changes. Its
CuaDriver.app is notarized and holds the Accessibility/Screen-Recording grants by
identity, so the permission churn stops mattering for input.

We keep our own target resolution (AX -> OCR -> vision -> screen point) and hand
cua-driver the point via a desktop-scope click; typing/keys go through its background
input. Everything degrades to the legacy mouse-controller when cua-driver is absent,
so a machine without it behaves exactly as before.
"""
import functools
import json
import os
import subprocess
import time

from . import config
from .log import get_logger

log = get_logger(__name__)

_APP = "CuaDriver"


def enabled():
    """cua-driver is the preferred executor unless config turns it off."""
    return bool(config.load().get("use_cua_driver", True))


@functools.lru_cache(maxsize=1)
def _bin():
    cands = [os.environ.get("CLAW_CUA_DRIVER"),
             os.path.expanduser("~/.local/bin/cua-driver"),
             "/usr/local/bin/cua-driver", "/opt/homebrew/bin/cua-driver"]
    for p in cands:
        if p and os.path.exists(p):
            return p
    from shutil import which
    return which("cua-driver")


def installed():
    return _bin() is not None


def available():
    """The daemon is up under CuaDriver's identity (so its grants apply)."""
    b = _bin()
    if not b:
        return False
    try:
        r = subprocess.run([b, "status"], capture_output=True, text=True, timeout=5)
        return "running" in (r.stdout + r.stderr).lower()
    except Exception:
        return False


def ensure_daemon():
    """Start the daemon via CuaDriver.app (LaunchServices -> its own identity, so the
    grants apply) if it isn't already up. Idempotent; cheap when already running."""
    if available():
        return True
    if not _bin():
        return False
    try:
        # --no-overlay: don't paint cua-driver's own agent cursor on screen. Its input is
        # already background (real cursor never moves); the overlay is just visual noise the
        # user reads as "something popped up / the cursor is going." Keep the screen calm.
        subprocess.run(["open", "-g", "-a", _APP, "--args", "serve", "--no-overlay"],
                       capture_output=True, timeout=10)
        for _ in range(12):
            if available():
                log.info("cua: daemon started")
                return True
            time.sleep(0.5)
    except Exception as e:
        log.warning("cua: daemon start failed: %s", e)
    return False


def _call(tool, args, timeout=20):
    b = _bin()
    if not b:
        raise RuntimeError("cua-driver not installed")
    r = subprocess.run([b, "call", tool, json.dumps(args)],
                       capture_output=True, text=True, timeout=timeout)
    out = (r.stdout or "").strip()
    i = out.find("{")               # strip any leading telemetry/noise
    if i > 0:
        out = out[i:]
    try:
        return json.loads(out) if out.startswith("{") else {"raw": out}
    except Exception:
        return {"raw": out, "stderr": (r.stderr or "")[:200]}


@functools.lru_cache(maxsize=1)
def _scale():
    """Backing scale factor — our targets are in POINTS, desktop-scope clicks want
    true screen PIXELS."""
    try:
        return float(_call("get_screen_size", {}).get("scale_factor") or 1.0)
    except Exception:
        return 1.0


def _frontmost_pid():
    try:
        r = subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to unix id of first process '
             'whose frontmost is true'],
            capture_output=True, text=True, timeout=3)
        s = (r.stdout or "").strip()
        return int(s) if s.isdigit() else None
    except Exception:
        return None


# ── the executor surface (mirrors pointer's click/type/key) ───────────────────

def click(x, y, button="left", double=False):
    """Background click at SCREEN POINTS (x, y). Cursor does NOT move. True on dispatch."""
    if not (enabled() and ensure_daemon()):
        return False
    s = _scale()
    args = {"x": round(x * s), "y": round(y * s), "scope": "desktop", "button": button}
    try:
        r = _call("double_click" if double else "click", args)
        ok = not r.get("error")
        log.info("cua: %sclick (%d,%d)x%.1f -> %s", "double-" if double else "",
                 x, y, s, "ok" if ok else r)
        return ok
    except Exception as e:
        log.warning("cua: click failed: %s", e)
        return False


def type_text(text):
    """Background text insertion into the focused app (AX). True on success."""
    if not (enabled() and ensure_daemon()):
        return False
    pid = _frontmost_pid()
    if not pid:
        return False
    try:
        r = _call("type_text", {"pid": pid, "text": text})
        ok = not r.get("error")
        log.info("cua: type_text %d chars -> %s", len(text), "ok" if ok else r)
        return ok
    except Exception as e:
        log.warning("cua: type_text failed: %s", e)
        return False


def press_key(key):
    """Background key press to the focused app (no focus steal). True on success."""
    if not (enabled() and ensure_daemon()):
        return False
    pid = _frontmost_pid()
    args = {"key": key}
    if pid:
        args["pid"] = pid
    try:
        return not _call("press_key", args).get("error")
    except Exception:
        return False


def scroll(direction="down", amount=3, by="line"):
    """Scroll the focused region in the background (no focus steal). direction:
    up/down/left/right; by: line|page; amount: notches/keystrokes."""
    if not (enabled() and ensure_daemon()):
        return False
    pid = _frontmost_pid()
    args = {"direction": direction, "amount": int(amount), "by": by}
    if pid:
        args["pid"] = pid
    try:
        ok = not _call("scroll", args).get("error")
        log.info("cua: scroll %s x%d (%s) -> %s", direction, amount, by, "ok" if ok else "fail")
        return ok
    except Exception as e:
        log.warning("cua: scroll failed: %s", e)
        return False


_SYS_CHROME = {"WindowManager", "Dock", "Window Server", "Control Center",
               "Notification Center", "Spotlight", "CursorUIViewService",
               "ThemeWidgetControlViewService", "WallpaperAgent", "Claw"}


def _front_window():
    """(pid, window_id, app_name) of the frontmost real on-screen window. Anchored on the
    OS's own notion of the frontmost app (osascript), not z-order guessing — the top of the
    window list is system chrome. This is the anchor for AX perception: the STRUCTURED,
    exact view of the screen (like a coding agent reading a file) instead of an OCR guess."""
    if not (enabled() and ensure_daemon()):
        return None
    try:
        d = _call("list_windows", {})
        wins = d if isinstance(d, list) else d.get("windows", [])
    except Exception as e:
        log.warning("cua: _front_window failed: %s", e)
        return None

    def best_window_for(pred, need_title=True):
        cand = [w for w in wins if w.get("is_on_screen") and w.get("pid")
                and w.get("window_id") and pred(w)
                and (not need_title or (w.get("title") or "").strip())]
        cand.sort(key=lambda w: w.get("z_index", -1), reverse=True)   # higher z = more front
        return cand[0] if cand else None

    fpid = _frontmost_pid()
    if fpid:
        w = best_window_for(lambda w: w.get("pid") == fpid, need_title=False)
        if w:
            return w.get("pid"), w.get("window_id"), w.get("app_name")
    # fallback: front-most non-chrome titled window
    w = best_window_for(lambda w: w.get("app_name") not in _SYS_CHROME)
    if w:
        return w.get("pid"), w.get("window_id"), w.get("app_name")
    return None


def ax_snapshot(limit=60):
    """A structured snapshot of the frontmost window: {app, pid, window_id, elements:
    [{index, role, label}]}. `index` is cua-driver's stable element_index — the 'mark'
    the model can click by (Set-of-Marks). None if no window is readable."""
    fw = _front_window()
    if not fw:
        return None
    pid, wid, app = fw
    try:
        d = _call("get_window_state", {"pid": pid, "window_id": wid})
        els = [{"index": e.get("element_index"), "role": e.get("role"),
                "label": (e.get("label") or "").strip()}
               for e in d.get("elements", []) if (e.get("label") or "").strip()]
    except Exception:
        els = []
    return {"app": app, "pid": pid, "window_id": wid, "elements": els[:limit]}


def ax_elements(limit=60):
    """The frontmost window's AX elements — structured [{index, role, label}], the exact
    text of what's on screen. Returns (app_name, elements) or (None, [])."""
    snap = ax_snapshot(limit)
    if not snap:
        return None, []
    return snap["app"], snap["elements"]


def click_at(pid, window_id, element_index):
    """Click one AX element by its (pid, window_id, element_index) — the exact mark from a
    prior ax_snapshot. Background, no cursor move. True on success."""
    if not (enabled() and ensure_daemon()):
        return False
    try:
        r = _call("click", {"pid": pid, "window_id": window_id, "element_index": element_index})
        ok = not r.get("error")
        log.info("cua: click_at pid=%s win=%s idx=%s -> %s", pid, window_id, element_index,
                 "ok" if ok else r)
        return ok
    except Exception as e:
        log.warning("cua: click_at failed: %s", e)
        return False


def click_element(target):
    """Click the AX element whose label best matches `target` — structured, exact, no
    vision guess, no cursor move. True on success, False if no confident match (caller
    then falls back to the vision path)."""
    fw = _front_window()
    if not fw:
        return False
    pid, wid, _app = fw
    try:
        d = _call("get_window_state", {"pid": pid, "window_id": wid})
        els = d.get("elements", [])
    except Exception:
        return False
    import difflib
    t = (target or "").lower().strip()
    best, best_score = None, 0.0
    for e in els:
        lbl = (e.get("label") or "").lower().strip()
        if not lbl:
            continue
        if t == lbl:
            score = 1.0
        elif t in lbl:            # target fully inside label — tighter label = better
            score = 0.7 + 0.3 * (len(t) / max(len(lbl), 1))
        elif lbl in t:            # label fully inside target
            score = 0.7 + 0.3 * (len(lbl) / max(len(t), 1))
        else:
            score = difflib.SequenceMatcher(None, t, lbl).ratio()
        # a clickable role is a strong hint
        if e.get("role") in ("AXButton", "AXLink", "AXMenuItem", "AXCheckBox", "AXRadioButton"):
            score += 0.05
        if score > best_score:
            best, best_score = e, score
    if not best or best_score < 0.6:
        return False
    try:
        r = _call("click", {"pid": pid, "window_id": wid, "element_index": best.get("element_index")})
        ok = not r.get("error")
        log.info("cua: AX click %r -> %r role=%s score=%.2f ok=%s", target,
                 best.get("label"), best.get("role"), best_score, ok)
        return ok
    except Exception as e:
        log.warning("cua: AX click failed: %s", e)
        return False


def launch_app(name=None, bundle_id=None):
    """Launch an app in the BACKGROUND (it does not steal foreground). True on success."""
    if not (enabled() and ensure_daemon()):
        return False
    args = {}
    if bundle_id:
        args["bundle_id"] = bundle_id
    elif name:
        args["name"] = name
    else:
        return False
    try:
        r = _call("launch_app", args)
        ok = not r.get("error")
        log.info("cua: launch_app %s -> %s", name or bundle_id, "ok" if ok else r)
        return ok
    except Exception as e:
        log.warning("cua: launch_app failed: %s", e)
        return False
