"""
Point & click — clicky's [POINT:x,y] trick, ported into Claw.

Given a screenshot and an instruction ("click the submit button"), a vision model
returns one or more [POINT:x,y:label] tags in IMAGE-PIXEL space. We scale those to
screen POINTS (Retina screenshots are 2x the logical points the cursor uses) and
drive the native cursor via the mouse-controller helper (runs under the app's
Accessibility permission).

Used for: "point to / show me where / click / press the X button / type … here".
"""
import pathlib
import re
import struct
import subprocess
import tempfile

from . import config, fast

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


def locate(query, image_path):
    """
    Locate the single best UI target for `query` on the screenshot.
    Returns (x, y) in SCREEN POINTS, or None if nothing matched / vision failed.
    This is the pure localization half (no cursor movement) — used by the guide
    lane to point at the first step's target without clicking.
    """
    try:
        pts = locate_targets(query, image_path)
    except Exception:
        return None
    if not pts:
        return None
    return pts[0]["x"], pts[0]["y"]


def locate_targets(instruction, image_path):
    """
    Ask the vision model for click targets. Returns [{x, y, label}] in SCREEN POINTS
    (already scaled from image pixels), best target first.
    """
    px = _png_size(image_path)
    sys = (
        "You see a screenshot of the user's screen. Find where to act for their request. "
        "Respond ONLY with one or more tags of the form [POINT:x,y:label] where x,y are "
        "PIXEL coordinates in THIS image (top-left origin) and label is what's there. "
        "Best/primary target first. If nothing matches, reply exactly NONE."
        + (f" The image is {px[0]}x{px[1]} pixels." if px else "")
    )
    raw = fast.vision_chat(sys, instruction, image_path)
    pts = [{"x": int(x), "y": int(y), "label": lbl.strip()}
           for x, y, lbl in _POINT_RE.findall(raw)]
    if not pts:
        return []
    # scale image pixels -> screen points
    screen = _screen_points()
    if px and screen and px[0]:
        sx, sy = screen[0] / px[0], screen[1] / px[1]
        for p in pts:
            p["x"] = round(p["x"] * sx)
            p["y"] = round(p["y"] * sy)
    return pts


def _run(*cmd):
    return subprocess.run([str(_BIN), *map(str, cmd)], capture_output=True, text=True, timeout=10)


def point_to(instruction, image_path=None, click=False, double=False, type_text=None):
    """
    Locate the target for `instruction` and move the cursor there.
    click/double -> also click. type_text -> type after clicking (form fill).
    Returns {found, x, y, label, action}.
    """
    image_path = image_path or screenshot()
    if not image_path:
        return {"found": False, "error": "no screenshot (grant Screen Recording)"}
    pts = locate_targets(instruction, image_path)
    if not pts:
        return {"found": False, "error": "target not found on screen"}
    t = pts[0]
    if double:
        _run("doubleclick", t["x"], t["y"]); action = "doubleclick"
    elif click:
        _run("click", t["x"], t["y"]); action = "click"
    else:
        _run("move", t["x"], t["y"]); action = "move"
    if type_text:
        _run("type", type_text); action += "+type"
    return {"found": True, "x": t["x"], "y": t["y"], "label": t["label"], "action": action}


if __name__ == "__main__":
    # quick test:  python -m core.pointer "the apple menu" [--click]
    import sys
    instruction = " ".join(a for a in sys.argv[1:] if not a.startswith("--")) or "the apple menu"
    do_click = "--click" in sys.argv
    print(f"[pointer] looking for: {instruction!r} (click={do_click})")
    print(point_to(instruction, click=do_click))

