"""
Operator — the Computer-Use-style agentic screen loop.

The point lane is ONE shot: locate a target, click once, no idea whether it worked.
This is the loop Anthropic's Computer Use runs — on OUR macOS executor, keyless via
the `claude` CLI (fast.vision_chat):

    screenshot -> decide ONE action -> execute -> screenshot AGAIN -> see the result
    and correct -> repeat, until the goal is met or the step budget runs out.

The correction loop is the whole point: a click that misses is visible in the next
screenshot, so the model retries instead of barrelling on. Perception is grounded —
each step feeds the model the OCR'd text on screen WITH real click coordinates
(pointer.ocr_all, Apple Vision), so "click the second video" resolves to a real box
rather than a guessed pixel. Actions run on pointer primitives (click/type/key/scroll).

This executes REAL input on the user's screen, so it only ever runs behind the
explicit `operate` lane, never speculatively.
"""
import json
import re
import time

from . import fast, pointer
from .log import get_logger

log = get_logger(__name__)

MAX_STEPS = 7
SETTLE_S = 0.6          # let the UI repaint before the next screenshot

_SYS = (
    "You operate a macOS screen to accomplish a goal. Each turn you receive a "
    "screenshot and a list of on-screen TEXT elements with their click coordinates. "
    "Reply with EXACTLY ONE next action as a single JSON object and nothing else:\n"
    '  {"action":"click","target":"<visible text to click>"}   preferred; we resolve the real box\n'
    '  {"action":"click","x":<int>,"y":<int>}                   only when no text label fits\n'
    '  {"action":"type","text":"<text to type into the focused field>"}\n'
    '  {"action":"key","keys":"enter"}       also: tab, esc, down, up, cmd+t, cmd+l, cmd+enter\n'
    '  {"action":"scroll","dy":<int>}        negative scrolls up\n'
    '  {"action":"done","note":"<what you accomplished>"}\n'
    '  {"action":"fail","note":"<why you are stuck>"}\n'
    "Rules: ONE action per turn. Prefer clicking by visible text over raw coordinates. "
    "After typing into a field the text is already there — do not retype it. Call done "
    "the moment the goal is visibly met, and fail if you are stuck after obvious "
    "attempts. Never invent coordinates when a matching text element is listed.\n"
    "The goal came from speech-to-text and may MIS-SPELL names — especially proper "
    "nouns, non-English titles, and brands (e.g. 'Venkateswara Suprabhatam' may arrive "
    "as 'Manctase Superbug'). Match by best phonetic/visual similarity to what's on "
    "screen; pick the closest real element rather than failing on an exact-text miss."
)


def run(goal, max_steps=MAX_STEPS, on_step=None):
    """Drive the screen toward `goal`. Returns
    {ok, message|error, steps:[action,…]}. `on_step(i, action)` is called after each
    decision (for a live 'step 2: clicking Compose' readout); its errors are swallowed."""
    steps = []
    for i in range(1, max_steps + 1):
        shot = pointer.screenshot()
        if not shot:
            return {"ok": False, "steps": steps,
                    "error": "I can't see the screen — grant Screen Recording, then "
                             "quit and reopen me."}
        elements = pointer.ocr_all(shot)
        action = _decide(goal, shot, elements, steps)
        log.info("operator step %d/%d: %s", i, max_steps, action)
        steps.append(action)
        if on_step:
            try:
                on_step(i, action)
            except Exception:
                pass
        act = action.get("action")
        if act == "done":
            return {"ok": True, "steps": steps,
                    "message": action.get("note") or "Done."}
        if act == "fail":
            return {"ok": False, "steps": steps,
                    "error": action.get("note") or "I couldn't finish that."}
        if not _execute(action):
            log.warning("operator: action did not execute: %s", action)
        time.sleep(SETTLE_S)
    return {"ok": False, "steps": steps,
            "error": f"I worked through {max_steps} steps without finishing — "
                     "tell me what to do next."}


def _decide(goal, shot, elements, steps):
    """One model turn: goal + screenshot + grounded OCR elements + prior steps -> the
    next action. Keyless via fast.vision_chat."""
    el_lines = "\n".join(f'  ({e["x"]},{e["y"]}) {e["label"]!r}' for e in elements[:40])
    prior = "\n".join(f"  {json.dumps(s)}" for s in steps[-6:]) or "  (none yet)"
    user = (
        f"GOAL: {goal}\n\n"
        f"ON-SCREEN TEXT (coordinates are click points):\n{el_lines or '  (no text read)'}\n\n"
        f"STEPS SO FAR:\n{prior}\n\n"
        "Reply with the single next action as one JSON object:"
    )
    try:
        raw = fast.vision_chat(_SYS, user, shot)
    except Exception as e:
        return {"action": "fail", "note": f"model call failed: {e}"}
    return _parse_action(raw)


def _parse_action(raw):
    """Pull the JSON action object out of the model's reply, defensively."""
    m = re.search(r"\{.*\}", raw or "", re.DOTALL)
    if not m:
        return {"action": "fail", "note": "no action in reply"}
    try:
        obj = json.loads(m.group(0))
    except Exception:
        return {"action": "fail", "note": "unparseable action"}
    if not isinstance(obj, dict) or "action" not in obj:
        return {"action": "fail", "note": "malformed action"}
    return obj


def _execute(action):
    """Perform one action on the pointer primitives. True when it actuated."""
    act = action.get("action")
    try:
        if act == "click":
            target = action.get("target")
            if target:
                # resolve by AX -> OCR -> vision, then click the real box center
                r = pointer.point_to(str(target), click=True)
                return bool(r.get("found") and not r.get("actuation_failed"))
            x, y = action.get("x"), action.get("y")
            if x is not None and y is not None:
                return pointer.click_point(int(x), int(y))
            return False
        if act == "type":
            return pointer.type_value(str(action.get("text", "")))
        if act == "key":
            return pointer.press_key(str(action.get("keys", "")))
        if act == "scroll":
            return pointer.scroll(int(action.get("dy", 0)))
    except Exception as e:
        log.warning("operator: execute error on %s: %s", action, e)
        return False
    return False
