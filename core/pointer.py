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
import pathlib
import re
import struct
import subprocess
import tempfile

from . import config, fast, screen

# the compiled Swift helper that moves/clicks/types under accessibility perm
_BIN = (pathlib.Path(__file__).resolve().parent.parent
        / "voice-app" / "resources" / "bin" / "mouse-controller")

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
        out = subprocess.run([str(_BIN), "screen"], capture_output=True, text=True, timeout=5)
        w, h = out.stdout.split()
        return int(w), int(h)
    except Exception:
        return None


def screenshot():
    """Capture the screen to a temp PNG (needs Screen Recording perm). Returns path or None."""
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
    if not pts:
        return []
    # scale image pixels -> screen points
    scr = _screen_points()
    if px and scr and px[0]:
        sx, sy = scr[0] / px[0], scr[1] / px[1]
        for p in pts:
            p["x"] = round(p["x"] * sx)
            p["y"] = round(p["y"] * sy)
    return pts


# ── the public locator ────────────────────────────────────────────────────────

def locate_targets(instruction, image_path=None, max_n=3, elements=None):
    """
    The best UI targets for `instruction` — AX first, vision as the fallback.
    Returns [{x, y, kind, label, w?, h?, role?, score?}] in SCREEN POINTS, best
    first. `w`/`h` are present ONLY for AX hits (a real frame); [] when nothing
    matched at all.

    AX wins on every axis that matters here (true frames, real labels, no model
    call, ~50-300ms) — vision is what rescues canvas/Electron/remote UIs that
    expose no useful AX tree.
    """
    hits = ax_targets(instruction, max_n=max_n, elements=elements)
    if hits:
        return hits
    if not image_path:
        return []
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


def _run(*cmd):
    return subprocess.run([str(_BIN), *map(str, cmd)], capture_output=True, text=True, timeout=10)


def point_to(instruction, image_path=None, click=False, double=False, type_text=None):
    """
    Locate the target for `instruction` and move the cursor there.
    click/double -> also click. type_text -> type after clicking (form fill).
    Returns {found, x, y, w?, h?, label, kind, action} — w/h present on an AX hit.
    The actuation path (mouse-controller) is unchanged; only the locating got smarter.
    """
    # AX needs no screenshot, so try it BEFORE paying for a capture + vision call.
    hits = ax_targets(instruction, max_n=1)
    if not hits:
        image_path = image_path or screenshot()
        if not image_path:
            return {"found": False, "error": "no screenshot (grant Screen Recording)"}
        try:
            hits = vision_targets(instruction, image_path)
        except Exception as e:
            return {"found": False, "error": str(e)}
    if not hits:
        return {"found": False, "error": "target not found on screen"}

    t = hits[0]
    if double:
        _run("doubleclick", t["x"], t["y"]); action = "doubleclick"
    elif click:
        _run("click", t["x"], t["y"]); action = "click"
    else:
        _run("move", t["x"], t["y"]); action = "move"
    if type_text:
        _run("type", type_text); action += "+type"

    out = {"found": True, "x": t["x"], "y": t["y"], "label": t.get("label", ""),
           "kind": t.get("kind", "vision"), "action": action}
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
