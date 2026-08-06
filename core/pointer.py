"""
Point & click — find a UI target and drive the native cursor to it.

TWO strategies, best-first:

  1. ACCESSIBILITY (core.screen) — ask macOS what's actually in the focused window.
     The AX tree gives every control's role, label and REAL FRAME, so "click the
     export button" resolves to the AXButton labelled "Export" by fuzzy-matching the
     phrase against those labels. We get an exact center AND a true bounding box
     (w/h) — which is what lets the overlay draw a tight box instead of a guess-ring.

  2. VISION (clicky's [POINT:x,y] trick) — fallback when AX finds nothing: canvas
     UIs, Electron apps with a poor AX tree, images, remote desktops. A vision model
     returns [POINT:x,y:label] in IMAGE-PIXEL space; we scale those to screen POINTS
     (Retina screenshots are 2x the logical points the cursor uses). A point only —
     no size — so the overlay falls back to its pulsing ring.

Everything downstream is in SCREEN POINTS (top-left origin): the mouse-controller
helper clicks there, the Electron overlay draws there.

Used for: "point to / show me where / click / press the X button / type … here".
"""
import difflib
import functools
import os
import pathlib
import re
import struct
import subprocess
import sys
import tempfile
import time

from . import config, fast, screen
from .log import get_logger

log = get_logger(__name__)

# ── the compiled Swift helper that moves/clicks/types under Accessibility ─────
#
# It does NOT ship inside the core; it ships with the Electron app. So its path
# cannot be derived from __file__ — that only works in a dev checkout.
#
#   dev        <repo>/core/pointer.py         -> <repo>/voice-app/resources/bin/…
#   packaged   …/Resources/core-dist/claw-core/_internal/core/pointer.py
#                                             -> …/Resources/bin/…
#
# The old code did `__file__.parent.parent / "voice-app" / …`, which in the
# packaged app resolved INSIDE PyInstaller's _internal/ — a path that has never
# existed. Every click, every point, every autofill keystroke failed with ENOENT
# in the packaged build, while working perfectly in dev. Resolve it against the
# real bundle instead, and check the candidates at CALL time (the app can be
# moved, and tests fake HOME).

def _bin_candidates():
    # 1. explicit override — the Electron side may hand us the exact path
    env = os.environ.get("CLAW_MOUSE_CONTROLLER")
    if env:
        yield pathlib.Path(env)

    # 2. packaged: sys.executable is …/Resources/core-dist/claw-core/claw-core,
    #    so Claw.app's Resources/ is three levels up. Walk up a few and look for
    #    bin/mouse-controller rather than hard-coding the depth.
    exe = pathlib.Path(sys.executable).resolve()
    for parent in list(exe.parents)[:5]:
        yield parent / "bin" / "mouse-controller"

    # 3. dev checkout, next to this file
    yield (pathlib.Path(__file__).resolve().parent.parent
           / "voice-app" / "resources" / "bin" / "mouse-controller")


def mouse_bin():
    """The first mouse-controller that actually exists, or None.

    None means Claw cannot click — the caller must SAY so, not pretend it did.
    """
    for p in _bin_candidates():
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None

_POINT_RE = re.compile(r"\[POINT:\s*(\d+)\s*,\s*(\d+)\s*:?\s*([^\]]*)\]")


def _png_size(path):
    """Read a PNG's pixel (width, height) from the IHDR header — no PIL needed."""
    with open(path, "rb") as f:
        head = f.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    w, h = struct.unpack(">II", head[16:24])
    return w, h


def _screen_points():
    """Main display logical size in points (for scaling image px -> cursor points)."""
    try:
        b = mouse_bin()
        if b is None:
            return None
        out = subprocess.run([str(b), "screen"], capture_output=True, text=True, timeout=5)
        w, h = out.stdout.split()
        return int(w), int(h)
    except Exception:
        return None


def screenshot():
    """A screen capture to a temp PNG, or None.

    THE CORE CANNOT CAPTURE ITS OWN SCREEN. It's spawned detached (backend.ts), so
    macOS treats it as its own responsible process and won't lend it the Claw APP's
    Screen Recording grant — its `screencapture` returns nothing, every time, which
    is the "turn on Screen Recording" that dogged every session. The Electron app
    DOES hold a stable grant (it's the bundle the user granted, and it never rebuilds
    when only the core does), so it captures via desktopCapturer and serves frames to
    us over loopback. We ask it first; `screencapture` stays only as a dev fallback."""
    url = os.environ.get("CLAW_SHOT_URL", "http://127.0.0.1:8849/shot")
    try:
        import urllib.request
        with urllib.request.urlopen(url, timeout=8) as resp:
            data = resp.read() if resp.status == 200 else b""
        if data:
            path = tempfile.mktemp(suffix=".png")
            with open(path, "wb") as f:
                f.write(data)
            return path
    except Exception:
        pass   # app not reachable (dev run, or not up yet) -> try our own capture
    path = tempfile.mktemp(suffix=".png")
    try:
        subprocess.run(["screencapture", "-x", "-t", "png", path], timeout=10, check=True)
        return path if pathlib.Path(path).exists() else None
    except Exception:
        return None


# ── strategy 1: resolve against the Accessibility tree ────────────────────────

# Words that carry no signal when matching a spoken phrase to an element label.
_STOP = {
    "the", "a", "an", "on", "in", "into", "at", "to", "for", "of", "my", "me",
    "please", "click", "clicks", "clicking", "press", "tap", "hit", "push",
    "select", "choose", "open", "go", "double", "right", "point", "show",
    "where", "is", "it", "that", "this", "then", "and", "put", "cursor",
    "fill", "type", "enter",
}
# A role word in the phrase ("the export BUTTON") is a strong hint — matching
# elements of that role get a bonus, others a penalty.
_ROLE_HINTS = {
    "button": {"AXButton", "AXToolbarButton", "AXMenuButton", "AXPopUpButton"},
    "link": {"AXLink"},
    "field": {"AXTextField", "AXSecureTextField", "AXSearchField", "AXComboBox"},
    "box": {"AXTextField", "AXTextArea", "AXCheckBox", "AXComboBox"},
    "bar": {"AXTextField", "AXSearchField"},
    "input": {"AXTextField", "AXTextArea", "AXSecureTextField"},
    "search": {"AXSearchField", "AXTextField"},
    "checkbox": {"AXCheckBox", "AXSwitch"},
    "toggle": {"AXCheckBox", "AXSwitch"},
    "switch": {"AXSwitch", "AXCheckBox"},
    "tab": {"AXTab", "AXTabButton"},
    "menu": {"AXMenuItem", "AXMenuBarItem", "AXMenuButton"},
    "dropdown": {"AXPopUpButton", "AXComboBox"},
    "icon": {"AXButton", "AXToolbarButton"},
}


def _norm(text):
    """Lowercase, strip punctuation, drop filler — the shape we match on."""
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return [w for w in words if w not in _STOP]


def _score(query_words, label, role, role_hints):
    """
    0-1 confidence that `label`/`role` is what the user asked for.
    Blends exact/substring hits with a fuzzy ratio, then applies the role hint.
    """
    label_words = _norm(label)
    if not query_words or not label_words:
        return 0.0
    q, l = " ".join(query_words), " ".join(label_words)

    if q == l:
        base = 1.0
    elif q in l or l in q:
        # "export" vs "export as csv" — the closer the lengths, the tighter the match
        base = 0.9 - min(0.25, abs(len(l) - len(q)) / max(len(l), len(q), 1) * 0.35)
    else:
        overlap = len(set(query_words) & set(label_words)) / len(set(query_words))
        fuzzy = difflib.SequenceMatcher(None, q, l).ratio()
        base = max(overlap * 0.85, fuzzy)

    if role_hints:
        base += 0.08 if role in role_hints else -0.15
    return max(0.0, min(1.0, base))


def ax_targets(instruction, max_n=3, elements=None):
    """
    Resolve `instruction` against the focused window's real AX elements.
    Returns [{x, y, w, h, label, role, kind: "ax", score}] — x/y is the element
    CENTER (where the cursor goes), w/h its true frame — best match first.
    [] when Accessibility is off, the app exposes no usable AX tree, or nothing
    scored above `screen_ax_match_min` (-> the caller falls back to vision).

    `elements` — a screen.ui_elements() list to match against, so a caller
    resolving several phrases (the guide lane, one per step) walks the AX tree once.
    """
    try:
        if not config.get("screen_ax_elements", True):
            return []
        if elements is None:
            elements = screen.ui_elements()
        if not elements:
            return []
        words = _norm(instruction)
        if not words:
            return []
        hints = set()
        for word in words:
            hints |= _ROLE_HINTS.get(word, set())
        # the role word itself ("button") shouldn't have to appear in the label too
        core = [w for w in words if w not in _ROLE_HINTS] or words

        floor = float(config.get("screen_ax_match_min", 0.62) or 0.62)
        scored = []
        for e in elements:
            s = _score(core, e["label"], e["role"], hints)
            if s >= floor:
                scored.append({
                    "x": round(e["x"] + e["w"] / 2), "y": round(e["y"] + e["h"] / 2),
                    "w": e["w"], "h": e["h"], "label": e["label"], "role": e["role"],
                    "kind": "ax", "score": round(s, 3),
                })
        scored.sort(key=lambda t: -t["score"])
        return scored[:max_n]
    except Exception:
        return []   # AX must never break a voice turn — vision still has a shot


# ── strategy 2: the vision model ──────────────────────────────────────────────

def vision_targets(instruction, image_path):
    """
    Ask the vision model for click targets. Returns [{x, y, label, kind: "vision"}]
    in SCREEN POINTS (scaled from image pixels), best target first. No w/h — a
    vision hit is a point, not a frame, so the overlay draws its ring instead of
    a box.
    """
    px = _png_size(image_path)
    sys = (
        "You see a screenshot of the user's screen. Find where to act for their request. "
        "Respond ONLY with one or more tags of the form [POINT:x,y:label] where x,y are "
        "PIXEL coordinates in THIS image (top-left origin) and label is what's there. "
        "Best/primary target first. If nothing matches, reply exactly NONE."
        + (f" The image is {px[0]}x{px[1]} pixels." if px else "")
    )
    # the OS already knows the app/URL — telling the model stops it guessing
    ctx = screen.context_line()
    if ctx:
        sys += f" Context: {ctx}"
    raw = fast.vision_chat(sys, instruction, image_path)
    pts = [{"x": int(x), "y": int(y), "label": lbl.strip(), "kind": "vision"}
           for x, y, lbl in _POINT_RE.findall(raw)]
    # Drop format-echo garbage: when the model can't find the target it sometimes
    # parrots the prompt's placeholder ("[POINT:400,39:label]") — that produced a
    # confident click on the tab bar. A label that just echoes the format is not a hit.
    pts = [p for p in pts if p["label"].lower() not in ("label", "x,y", "x, y", "x,y:label")]
    if not pts:
        log.info("vision: no usable target for %r (raw=%r)", instruction, raw[:80])
        return []
    # scale image pixels -> screen points
    scr = _screen_points()
    if px and scr and px[0]:
        sx, sy = scr[0] / px[0], scr[1] / px[1]
        for p in pts:
            p["x"] = round(p["x"] * sx)
            p["y"] = round(p["y"] * sy)
    return pts


# ── strategy 2.5: read the on-screen TEXT with Apple Vision OCR ────────────────
#
# Between AX (exact, but blind to web/canvas/Electron content) and the vision model
# (sees everything, but GUESSES pixel coordinates — the source of every wrong click
# in the logs), there is a third option that is both exact AND content-aware: OCR.
# Apple's Vision framework — the same engine screenpipe uses on macOS — reads the
# text actually painted on screen and hands back real bounding boxes. "Click Compose"
# stops being "a model eyeballs where Compose probably is" and becomes "find the word
# Compose, click the middle of its box." On-device, keyless, no daemon.

@functools.lru_cache(maxsize=1)
def _vision_ok():
    try:
        import Vision  # noqa: F401
        import Quartz  # noqa: F401
        from Cocoa import NSURL  # noqa: F401
        return True
    except Exception:
        return False


def _ocr_lines(image_path):
    """Run Apple Vision OCR once. Returns (lines, sw, sh) where lines is
    [(text, (nx, ny, nw, nh))] with NORMALIZED bottom-left boxes and sw/sh are the
    display's logical points. ([], 0, 0) when OCR is unavailable/failed."""
    if not _vision_ok():
        return [], 0, 0
    import Vision
    import Quartz
    from Cocoa import NSURL
    try:
        url = NSURL.fileURLWithPath_(image_path)
        src = Quartz.CGImageSourceCreateWithURL(url, None)
        cg = src and Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
        if not cg:
            return [], 0, 0
        req = Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(1)            # 1 = accurate
        req.setUsesLanguageCorrection_(True)
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(cg, None)
        handler.performRequests_error_([req], None)
        results = list(req.results() or [])
    except Exception as e:
        log.warning("ocr: Vision request failed: %s", e)
        return [], 0, 0
    scr = _screen_points() or (Quartz.CGImageGetWidth(cg), Quartz.CGImageGetHeight(cg))
    lines = [(r.text(),
              (r.boundingBox().origin.x, r.boundingBox().origin.y,
               r.boundingBox().size.width, r.boundingBox().size.height))
             for r in results]
    return lines, scr[0], scr[1]


def ocr_targets(instruction, image_path, max_n=3):
    """
    Resolve `instruction` against on-screen TEXT via Apple Vision OCR. Returns
    [{x, y, w, h, label, kind: "ocr", score}] in SCREEN POINTS, best first. [] when
    the binding is missing, the capture can't be read, or nothing matches well.
    """
    lines, sw, sh = _ocr_lines(image_path)
    if not lines:
        return []
    hits = _ocr_rank(instruction, lines, sw, sh, max_n)
    if hits:
        log.info("ocr: %r -> %r @ (%d,%d) score=%.2f (of %d lines)", instruction,
                 hits[0]["label"], hits[0]["x"], hits[0]["y"], hits[0]["score"], len(lines))
    else:
        log.info("ocr: no confident match for %r among %d lines", instruction, len(lines))
    return hits


def ocr_all(image_path, max_n=50):
    """Every OCR'd line as a screen-point element {x, y, w, h, label} (top-to-bottom).
    The grounding an agent loop reads so it acts on REAL coordinates, not guesses."""
    lines, sw, sh = _ocr_lines(image_path)
    out = []
    for text, (nx, ny, nw, nh) in lines:
        if not (text or "").strip():
            continue
        out.append({
            "x": round((nx + nw / 2.0) * sw),
            "y": round((1.0 - ny - nh / 2.0) * sh),
            "w": round(nw * sw), "h": round(nh * sh), "label": text.strip(),
        })
    out.sort(key=lambda e: (e["y"], e["x"]))
    return out[:max_n]


def scroll(dy, dx=0):
    """Scroll the wheel by dy lines (negative = up/away). In-process CGEvent."""
    Q = _quartz()
    if Q is None:
        return False
    try:
        ev = Q.CGEventCreateScrollWheelEvent(None, Q.kCGScrollEventUnitLine,
                                             2, int(dy), int(dx))
        Q.CGEventPost(Q.kCGHIDEventTap, ev)
        return True
    except Exception:
        return False


def _ocr_rank(instruction, lines, sw, sh, max_n=3):
    """Pure ranking of OCR lines against `instruction`, split out so the matching and
    coordinate math are testable without a live Vision call. `lines` is
    [(text, (nx, ny, nw, nh))] with NORMALIZED, bottom-left-origin boxes; returns
    screen-point targets (top-left origin), best first, score >= 0.6."""
    qwords = _norm(instruction)
    scored = []
    for text, (nx, ny, nw, nh) in lines:
        if not text:
            continue
        score = _score(qwords, text, None, None)
        if score <= 0:
            continue
        scored.append({
            "x": round((nx + nw / 2.0) * sw),
            "y": round((1.0 - ny - nh / 2.0) * sh),
            "w": round(nw * sw), "h": round(nh * sh),
            "label": text.strip(), "kind": "ocr", "score": round(score, 3),
        })
    scored.sort(key=lambda t: t["score"], reverse=True)
    return [t for t in scored if t["score"] >= 0.6][:max_n]


# ── the public locator ────────────────────────────────────────────────────────

def locate_targets(instruction, image_path=None, max_n=3, elements=None):
    """
    The best UI targets for `instruction` — AX, then OCR, then the vision model.
    Returns [{x, y, kind, label, w?, h?, role?, score?}] in SCREEN POINTS, best
    first. w/h are present for AX and OCR hits (a real box); [] when nothing matched.

    Order is by trustworthiness: AX (true frames, real labels, no model call) →
    OCR (exact text + real boxes, reads web/Electron content AX can't) → vision
    (sees anything, but guesses coordinates, so it's the last resort).
    """
    hits = ax_targets(instruction, max_n=max_n, elements=elements)
    if hits:
        return hits
    if not image_path:
        return []
    hits = ocr_targets(instruction, image_path, max_n=max_n)
    if hits:
        return hits
    try:
        return vision_targets(instruction, image_path)[:max_n]
    except Exception:
        return []


def locate(query, image_path=None):
    """
    Locate the single best UI target for `query`. Returns (x, y) in SCREEN POINTS,
    or None. The pure localization half (no cursor movement) — kept for callers
    that only want a point; use locate_targets() when you want the box too.
    """
    try:
        hits = locate_targets(query, image_path, max_n=1)
    except Exception:
        return None
    if not hits:
        return None
    return hits[0]["x"], hits[0]["y"]


class MouseControllerMissing(RuntimeError):
    """The Swift helper isn't on disk, so Claw physically cannot click or type.

    Raised — never swallowed — so the point lane says "I can't control the mouse"
    instead of reporting a click it never made. Claiming an action you did not
    take is the same lie as inventing a fact you never read.
    """


def _run(*cmd):
    b = mouse_bin()
    if b is None:
        raise MouseControllerMissing(
            "mouse-controller not found — Claw can't move the cursor. "
            "Tried: " + ", ".join(str(p) for p in _bin_candidates()))
    return subprocess.run([str(b), *map(str, cmd)], capture_output=True, text=True, timeout=10)


# ── typing a SECRET (core/autofill.py) ────────────────────────────────────────
#
# `_run("type", text)` hands the text to the mouse-controller helper as an ARGV
# ARGUMENT. Argv is world-readable: while that process lives, any other process on
# the machine can read the string straight out of `ps aux`. For "hello" that's
# nothing. For a PAN, a passport number or a bank account it is exactly the leak
# the whole placeholder design exists to prevent — the value would survive the
# model only to be published to the process table on its last hop.
#
# So Claw types secrets ITSELF: CGEvent keyboard events posted from this process,
# via the same Accessibility grant screen.py already uses. The value goes
# profile.yaml -> memory -> keystroke and touches nothing else. No argv, no
# clipboard (a clipboard manager would archive it), no subprocess, no temp file.
#
# Non-sensitive text may fall back to the helper if pyobjc is missing. A SENSITIVE
# value never falls back — it fails honestly instead. Losing a fill is recoverable;
# leaking a national ID is not.

_KEY_A = 0x00
_KEY_DELETE = 0x33
_KEY_TAB = 0x30


@functools.lru_cache(maxsize=1)
def _quartz():
    try:
        import Quartz
        return Quartz
    except Exception:
        return None


def _post(event):
    Q = _quartz()
    Q.CGEventPost(Q.kCGSessionEventTap, event)


def _type_in_process(text, per_char_delay=0.004):
    """
    Type `text` by posting unicode CGEvents from THIS process. True on success,
    False when pyobjc/Quartz isn't available. Raises nothing on a normal path.

    One event pair per character (keyboardSetUnicodeString with virtualKey 0) —
    the same trick mouse-controller.swift uses, minus the argv.
    """
    Q = _quartz()
    if Q is None:
        return False
    src = Q.CGEventSourceCreate(Q.kCGEventSourceStateCombinedSessionState)
    for ch in str(text):
        down = Q.CGEventCreateKeyboardEvent(src, 0, True)
        up = Q.CGEventCreateKeyboardEvent(src, 0, False)
        if down is None or up is None:
            return False
        # ZERO THE MODIFIERS — and this is not paranoia, it's a bug we hit.
        # A new CGEvent inherits the event source's CURRENT modifier state, so the
        # ⌘ from clear_focused()'s ⌘A was still set on every character that
        # followed: "ada@example.com" arrived as ⌘a, ⌘d, ⌘a… — a burst of menu
        # shortcuts, and an empty field. The read-back caught it (it reported
        # DIFFERS rather than success), which is exactly why the read-back exists.
        Q.CGEventSetFlags(down, 0)
        Q.CGEventSetFlags(up, 0)
        Q.CGEventKeyboardSetUnicodeString(down, len(ch), ch)
        Q.CGEventKeyboardSetUnicodeString(up, len(ch), ch)
        _post(down)
        _post(up)
        time.sleep(per_char_delay)
    return True


def _tap_key(keycode, command=False):
    """One keystroke, with ⌘ either held or explicitly NOT held (see above — an
    inherited stray modifier is how this silently turns typing into shortcuts)."""
    Q = _quartz()
    if Q is None:
        return False
    src = Q.CGEventSourceCreate(Q.kCGEventSourceStateCombinedSessionState)
    flags = Q.kCGEventFlagMaskCommand if command else 0
    for is_down in (True, False):
        e = Q.CGEventCreateKeyboardEvent(src, keycode, is_down)
        if e is None:
            return False
        Q.CGEventSetFlags(e, flags)
        _post(e)
        time.sleep(0.01)
    return True


_KEYCODES = {
    "return": 0x24, "enter": 0x24, "tab": 0x30, "space": 0x31, "delete": 0x33,
    "backspace": 0x33, "escape": 0x35, "esc": 0x35,
    "left": 0x7B, "right": 0x7C, "down": 0x7D, "up": 0x7E,
    "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04, "g": 0x05, "z": 0x06,
    "x": 0x07, "c": 0x08, "v": 0x09, "b": 0x0B, "q": 0x0C, "w": 0x0D, "e": 0x0E,
    "r": 0x0F, "y": 0x10, "t": 0x11, "o": 0x1F, "u": 0x20, "i": 0x22, "p": 0x23,
    "l": 0x25, "j": 0x26, "k": 0x28, "n": 0x2D, "m": 0x2E,
    "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "5": 0x17, "6": 0x16, "7": 0x1A,
    "8": 0x1C, "9": 0x19, "0": 0x1D,
}


def press_key(spec):
    """Press a key or a modifier+key combo: "enter", "tab", "esc", "down",
    "cmd+t", "cmd+l", "shift+tab". True on success. In-process CGEvent."""
    Q = _quartz()
    if Q is None:
        return False
    parts = [p.strip().lower() for p in str(spec).split("+") if p.strip()]
    if not parts:
        return False
    keycode = _KEYCODES.get(parts[-1])
    if keycode is None:
        return False
    mods = set(parts[:-1])
    flags = 0
    if mods & {"cmd", "command", "meta", "win"}:
        flags |= Q.kCGEventFlagMaskCommand
    if "shift" in mods:
        flags |= Q.kCGEventFlagMaskShift
    if mods & {"alt", "option", "opt"}:
        flags |= Q.kCGEventFlagMaskAlternate
    if mods & {"ctrl", "control"}:
        flags |= Q.kCGEventFlagMaskControl
    src = Q.CGEventSourceCreate(Q.kCGEventSourceStateCombinedSessionState)
    for is_down in (True, False):
        e = Q.CGEventCreateKeyboardEvent(src, keycode, is_down)
        if e is None:
            return False
        Q.CGEventSetFlags(e, flags)
        _post(e)
        time.sleep(0.01)
    return True


# macOS hardware media keys (NX_KEYTYPE_*). These control whatever app owns media —
# VLC, YouTube, Spotify, Music, QuickTime — WITHOUT it being frontmost or focused, so
# "play/pause" and "next" work regardless of what the user is looking at.
_MEDIA_KEYS = {"playpause": 16, "play": 16, "pause": 16, "next": 17, "previous": 18,
               "prev": 18, "fast": 19, "rewind": 20, "volup": 0, "voldown": 1, "mute": 7}


def media_key(name="playpause"):
    """Send a system media key (play/pause, next, previous, volume). True on success."""
    code = _MEDIA_KEYS.get(str(name).lower().replace(" ", ""))
    if code is None:
        return False
    try:
        from AppKit import NSEvent
        import Quartz
    except Exception:
        return False
    try:
        for down in (True, False):
            flags = 0xa00 if down else 0xb00
            data1 = (code << 16) | ((0xa if down else 0xb) << 8)
            ev = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                14, (0, 0), flags, 0, 0, None, 8, data1, -1)   # 14=NSSystemDefined, subtype 8=media
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev.CGEvent())
        return True
    except Exception as e:
        log.warning("media_key %r failed: %s", name, e)
        return False


def clear_focused():
    """⌘A then Delete — empty the focused field before typing, so a fill never
    APPENDS to whatever was already sitting in the box."""
    if not _tap_key(_KEY_A, command=True):
        return False
    time.sleep(0.02)
    return _tap_key(_KEY_DELETE)


def delete_selection():
    """One Delete — removes the SELECTED text and nothing else.

    Used to kill a browser's inline autocomplete: Safari answers a typed value by
    appending its own completion as a *selected* suffix, so the field ends up
    holding "+91 90000 11111ai" when Claw typed "+91 90000 11111". Deleting the
    selection removes exactly the suffix the browser added. autofill.py only ever
    fires this when the read-back proves the field starts with what we typed and
    grew — and it re-reads afterwards to confirm."""
    return _tap_key(_KEY_DELETE)


def type_value(text, sensitive=False):
    """
    Type `text` into whatever is focused.

    sensitive=True  -> in-process CGEvents ONLY. If that path is unavailable we
                       return False and type NOTHING; we do not quietly downgrade
                       to the argv helper. (A refusal is recoverable. `ps aux`
                       is not.)
    sensitive=False -> same path, with the helper as a fallback.
    """
    # Background AX insert via cua-driver (no focus steal) for NON-secret text. Never
    # for secrets: cua-driver takes the text as a subprocess arg (argv-visible) — the
    # exact leak the in-process CGEvent path exists to avoid.
    if not sensitive:
        try:
            from . import driver
            if driver.enabled() and driver.type_text(text):
                return True
        except Exception:
            pass
    if _type_in_process(text):
        return True
    if sensitive:
        return False        # never let a secret reach argv
    try:
        return _run("type", text).returncode == 0
    except Exception:
        return False


def click_point(x, y):
    """Click a screen point.

    Prefers cua-driver: the click is dispatched PID-SCOPED in the background, so the
    real cursor never moves and focus never changes. Falls back to the mouse-controller
    (which does move the cursor) when cua-driver isn't installed/running.

    MouseControllerMissing PROPAGATES from the fallback: if neither path can click,
    autofill must say so rather than report every field as "wouldn't focus".
    """
    try:
        from . import driver
        if driver.enabled() and driver.click(x, y):
            return True
    except Exception:
        pass
    try:
        return _run("click", int(x), int(y)).returncode == 0
    except MouseControllerMissing:
        raise
    except Exception:
        return False


def point_to(instruction, image_path=None, click=False, double=False, type_text=None):
    """
    Locate the target for `instruction` and move the cursor there.
    click/double -> also click. type_text -> type after clicking (form fill).
    Returns {found, x, y, w?, h?, label, kind, action} — w/h present on an AX hit.
    The actuation path (mouse-controller) is unchanged; only the locating got smarter.
    """
    log.info("point: locate %r (click=%s double=%s type=%s)",
             instruction, click, double, bool(type_text))
    # AX needs no screenshot, so try it BEFORE paying for a capture.
    hits = ax_targets(instruction, max_n=1)
    method = "ax"
    if not hits:
        image_path = image_path or screenshot()
        if not image_path:
            log.warning("point: no AX match and no screenshot for %r "
                        "(Screen Recording not granted?)", instruction)
            return {"found": False, "error": "no screenshot (grant Screen Recording)"}
        # OCR before the vision model: exact text + real boxes beats guessed pixels.
        hits = ocr_targets(instruction, image_path, max_n=1)
        method = "ocr"
        if not hits:
            method = "vision"
            try:
                hits = vision_targets(instruction, image_path)
            except Exception as e:
                log.warning("point: vision lookup failed for %r: %s", instruction, e)
                return {"found": False, "error": str(e)}
    if not hits:
        log.info("point: no target for %r (method=%s)", instruction, method)
        return {"found": False, "error": "target not found on screen"}

    t = hits[0]
    verb = "doubleclick" if double else "click" if click else "move"
    action = verb
    # Actuate. A click/double-click prefers cua-driver (background, no cursor move);
    # a bare "move" (pointing at something) still uses the helper because there IS no
    # visible move in the background model. rc: 0 = ok, non-zero = the click didn't land.
    rc = 0
    used_bg = False
    if verb in ("click", "doubleclick"):
        try:
            from . import driver
            if driver.enabled() and driver.click(t["x"], t["y"], double=double):
                used_bg = True
        except Exception:
            pass
    if not used_bg:
        rc = _run(verb, t["x"], t["y"]).returncode
    log.info("point: %s at (%d,%d) label=%r method=%s via=%s rc=%d",
             action, t["x"], t["y"], t.get("label", ""), method,
             "cua" if used_bg else "helper", rc)
    if type_text:
        typed_ok = False
        try:
            from . import driver
            if driver.enabled() and driver.type_text(type_text):
                typed_ok = True
        except Exception:
            pass
        trc = 0 if typed_ok else _run("type", type_text).returncode
        action += "+type"
        log.info("point: typed %d chars via=%s rc=%d",
                 len(type_text), "cua" if typed_ok else "helper", trc)
        rc = rc or trc

    out = {"found": True, "x": t["x"], "y": t["y"], "label": t.get("label", ""),
           "kind": t.get("kind", "vision"), "action": action}
    if rc != 0:
        out["actuation_failed"] = True
        log.warning("point: actuation rc=%d for %r — the click may not have registered",
                    rc, instruction)
    if t.get("w") and t.get("h"):
        out["w"], out["h"] = t["w"], t["h"]
    return out


if __name__ == "__main__":
    # quick test:  python -m core.pointer "the apple menu" [--click]
    import sys
    instruction = " ".join(a for a in sys.argv[1:] if not a.startswith("--")) or "the apple menu"
    do_click = "--click" in sys.argv
    print(f"[pointer] looking for: {instruction!r} (click={do_click})")
    print(f"[pointer] AX candidates: {ax_targets(instruction)}")
    print(point_to(instruction, click=do_click))
