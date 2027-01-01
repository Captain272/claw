"""
A simulated screen — so the agent's perceive -> act -> verify loop can be evaluated.

WHY. The agentic brain's defining loop is `see` the screen, act on it (click, type,
press a key), then look again to confirm. That loop cannot be benchmarked on the
user's real Mac: a wrong click is a real click, the screen is different on every run,
and the first multi-trial benchmark pressed Ctrl+C in a live terminal. `dry_act`
made the tools harmless, but a tool that answers "clicked" and changes nothing tells
the agent nothing — it cannot fill a form it never sees change. Measured on the
2027-01-01 run: 3 of the brain's 22 tools were ever called, and no screen tool at all.

WHAT. A tiny stateful UI described by a scenario: named screens, each a list of
elements. While a scene is loaded (and only under `dry_act`), the brain's screen
tools read and write THIS instead of the machine:

    see          the current screen, numbered exactly like the real `see`
    click_index  click element N from the last `see`
    click        click an element by its label
    type_text    append to the focused text field
    press_key    enter (submits the field's `enter:` target), backspace, tab
    clear_field  empty the focused text field
    scroll       recorded, changes nothing
    open_app     switch to the screen the scene maps that app to

Every action lands in `events`, and the end state (which screen, every field's value,
what was clicked) is what the benchmark grades — the state the agent LEFT, not the
sentence it said about it. Same idea as tau-bench's simulated database.

It deliberately models only what those checks need. Element keys:

    id, label        required. ids are unique across the whole scene.
    role             Button (default) | TextField | CheckBox | StaticText | Link ...
    value            initial value of a text field, or "on"/"off" for a toggle
    toggle: true     a click flips value between "on" and "off"
    event: name      a click records "event:name"
    goto: screen     a click moves to that screen
    needs: [ids]     text fields that must be non-empty for the click to go through;
                     otherwise "event:<name>_rejected" is recorded and `else_goto`
                     (if any) is shown instead — a form that refuses to submit
    enter: id        on a text field: pressing Enter clicks that element

Pure Python, no I/O, one process-wide scene guarded by a lock (turns are serialized).
"""
import copy
import threading

TOOLS = ("see", "click_index", "click", "type_text", "press_key", "clear_field",
         "scroll", "open_app",
         # the browser tools too: with a scene loaded NOTHING may read or drive the real
         # machine. On the first live run `read_page` was still real, so the agent read
         # the tab the user actually had open and that page's text went to the model.
         "read_page", "web_click", "web_type", "connect_browser")
_TEXT_ROLES = {"textfield", "textarea", "searchfield", "combobox", "securetextfield"}
_STATIC_ROLES = {"statictext", "heading", "image"}

_lock = threading.Lock()
_S = {"scene": None}


def _is_text(el):
    return str(el.get("role", "Button")).lower() in _TEXT_ROLES


def _is_static(el):
    return str(el.get("role", "Button")).lower() in _STATIC_ROLES


def validate(scene):
    """Every problem with a scene, as sentences. Empty list = usable. A scene that
    points at a screen or element that does not exist must fail at load, loudly — a
    typo that silently strands the agent would be scored as the agent's failure."""
    problems = []
    if not isinstance(scene, dict):
        return ["a scene must be a mapping"]
    screens = scene.get("screens")
    if not isinstance(screens, dict) or not screens:
        return ["a scene needs a non-empty `screens` mapping"]
    start = scene.get("start") or next(iter(screens))
    if start not in screens:
        problems.append(f"start screen {start!r} is not defined")
    ids = {}
    for name, scr in screens.items():
        els = (scr or {}).get("elements")
        if not isinstance(els, list) or not els:
            problems.append(f"screen {name!r} has no elements")
            continue
        for el in els:
            if not isinstance(el, dict) or not el.get("id") or not el.get("label"):
                problems.append(f"screen {name!r}: every element needs an id and a label")
                continue
            if el["id"] in ids:
                problems.append(f"element id {el['id']!r} is used on {ids[el['id']]!r} and {name!r}")
            ids[el["id"]] = name
    for name, scr in screens.items():
        for el in (scr or {}).get("elements") or []:
            if not isinstance(el, dict):
                continue
            for key in ("goto", "else_goto"):
                if el.get(key) and el[key] not in screens:
                    problems.append(f"{el.get('id')!r}: {key} -> unknown screen {el[key]!r}")
            for need in el.get("needs") or []:
                if need not in ids:
                    problems.append(f"{el.get('id')!r}: needs unknown element {need!r}")
            if el.get("enter") and el["enter"] not in ids:
                problems.append(f"{el.get('id')!r}: enter -> unknown element {el['enter']!r}")
    for app, target in (scene.get("apps") or {}).items():
        if target not in screens:
            problems.append(f"apps: {app!r} -> unknown screen {target!r}")
    return problems


def load(scene):
    """Install a scene. Returns the list of problems; nothing is installed if any."""
    problems = validate(scene)
    if problems:
        return problems
    scene = copy.deepcopy(scene)
    screens = scene["screens"]
    values = {}
    for scr in screens.values():
        for el in scr["elements"]:
            if _is_text(el):
                values[el["id"]] = str(el.get("value") or "")
            elif el.get("toggle"):
                values[el["id"]] = "on" if str(el.get("value", "off")).lower() == "on" else "off"
    with _lock:
        _S["scene"] = {
            "app": str(scene.get("app") or "App"),
            "apps": {str(k).lower(): v for k, v in (scene.get("apps") or {}).items()},
            "screens": screens,
            "screen": scene.get("start") or next(iter(screens)),
            "values": values, "focus": None, "events": [],
            "marks": None,          # (screen, [element ids]) from the last `see`
            "sees": 0,
        }
    return []


def clear():
    with _lock:
        _S["scene"] = None


def active():
    return _S["scene"] is not None


def state():
    """What the benchmark grades: where the agent ended up and what it did."""
    with _lock:
        s = _S["scene"]
        if s is None:
            return {"active": False}
        return {"active": True, "screen": s["screen"], "values": dict(s["values"]),
                "focus": s["focus"], "events": list(s["events"]), "sees": s["sees"]}


# --------------------------------------------------------------------------
# the tools
# --------------------------------------------------------------------------

def _elements(s):
    return s["screens"][s["screen"]]["elements"]


def _find(s, el_id):
    for scr in s["screens"].values():
        for el in scr["elements"]:
            if el["id"] == el_id:
                return el
    return None


def _shown(s, el):
    """An element as the agent reads it: the label, plus the live value of a field or
    a toggle — so a second `see` shows what the last action actually changed."""
    label = str(el["label"])
    if _is_text(el):
        v = s["values"].get(el["id"], "")
        return f'{label} — value: "{v}"' if v else f"{label} — empty"
    if el.get("toggle"):
        return f"{label} — {s['values'].get(el['id'], 'off')}"
    return label


def _see(s):
    scr = s["screens"][s["screen"]]
    els = scr["elements"]
    s["marks"] = (s["screen"], [el["id"] for el in els])
    s["sees"] += 1
    head = f"FRONTMOST APP / WINDOW / URL: {s['app']} — {scr.get('window') or s['screen']}"
    lines = [f"{i + 1}. [{el.get('role', 'Button')}] {_shown(s, el)}"
             for i, el in enumerate(els)]
    return (head + "\n\nON SCREEN (numbered — click a number with click_index):\n"
            + "\n".join(lines))


def _click(s, el):
    s["events"].append(f"click:{el['id']}")
    if _is_static(el):
        return "clicked " + str(el["label"])
    s["focus"] = el["id"] if _is_text(el) else None
    if el.get("toggle"):
        s["values"][el["id"]] = "off" if s["values"].get(el["id"]) == "on" else "on"
    missing = [n for n in el.get("needs") or [] if not s["values"].get(n, "").strip()]
    if missing:
        s["events"].append(f"event:{el.get('event') or el['id']}_rejected")
        if el.get("else_goto"):
            s["screen"] = el["else_goto"]
            s["events"].append(f"screen:{s['screen']}")
        return "clicked " + str(el["label"])
    if el.get("event"):
        s["events"].append(f"event:{el['event']}")
    if el.get("goto"):
        s["screen"] = el["goto"]
        s["events"].append(f"screen:{s['screen']}")
    return "clicked " + str(el["label"])


def _click_index(s, args):
    try:
        n = int(str(args.get("number", "")).strip())
    except ValueError:
        n = 0
    marks = s["marks"]
    if not marks or marks[0] != s["screen"] or n < 1 or n > len(marks[1]):
        s["events"].append("stale_click")
        return "that number isn't on the current screen — call see first"
    return _click(s, _find(s, marks[1][n - 1]))


def _match(s, target):
    """Best element for a spoken target: exact label, else the label contains the
    target or the target contains the label. Clickable elements beat static text."""
    t = " ".join(str(target).lower().split())
    if not t:
        return None
    best, best_rank = None, 99
    for el in _elements(s):
        label = " ".join(str(el["label"]).lower().split())
        if label == t:
            rank = 0
        elif t in label or label in t:
            rank = 2
        else:
            continue
        rank += 1 if _is_static(el) else 0
        if rank < best_rank:
            best, best_rank = el, rank
    return best


def _click_target(s, args):
    target = str(args.get("target", ""))
    el = _match(s, target)
    if el is None:
        s["events"].append(f"miss:{target.lower()[:40]}")
        return "could not find " + target
    return _click(s, el)


def _focused_text(s):
    el = _find(s, s["focus"]) if s["focus"] else None
    on_screen = el is not None and any(e["id"] == el["id"] for e in _elements(s))
    return el if (on_screen and _is_text(el)) else None


def _type(s, args):
    el = _focused_text(s)
    if el is None:
        s["events"].append("type_unfocused")
        return "type failed — is a field focused?"
    text = str(args.get("text", ""))
    s["values"][el["id"]] += text
    s["events"].append(f"type:{el['id']}")
    return "typed"


def _press(s, args):
    raw = str(args.get("key", ""))
    key = raw.strip().lower()
    s["events"].append(f"key:{key}")
    el = _focused_text(s)
    if key in ("enter", "return") and el is not None and el.get("enter"):
        _click(s, _find(s, el["enter"]))
    elif key in ("backspace", "delete") and el is not None:
        s["values"][el["id"]] = s["values"][el["id"]][:-1]
    elif key == "tab":
        texts = [e["id"] for e in _elements(s) if _is_text(e)]
        if texts:
            i = texts.index(s["focus"]) + 1 if s["focus"] in texts else 0
            s["focus"] = texts[i % len(texts)]
    return "pressed " + raw


def _clear(s, args):
    el = _focused_text(s)
    if el is None:
        return "clear failed — click the field first"
    s["values"][el["id"]] = ""
    s["events"].append(f"clear:{el['id']}")
    return "cleared"


def _scroll(s, args):
    s["events"].append(f"scroll:{str(args.get('direction', 'down')).lower()}")
    return "scrolled"


def _open_app(s, args):
    target = str(args.get("target", ""))
    s["events"].append(f"open_app:{target.lower()[:40]}")
    screen = s["apps"].get(target.strip().lower())
    if screen:
        s["screen"], s["focus"] = screen, None
        s["events"].append(f"screen:{screen}")
    return "opened " + target


def _read_page(s, args):
    """The current screen as page text. It does NOT number anything: click_index
    still needs a `see`, exactly as with the real tools."""
    scr = s["screens"][s["screen"]]
    s["events"].append("read_page")
    body = "\n".join(_shown(s, el) for el in scr["elements"])
    return (f"URL: sim://{s['app'].lower()}/{s['screen']}\n"
            f"TITLE: {scr.get('window') or s['screen']}\n\n{body}")


def _web_type(s, args):
    into = str(args.get("into") or "").strip()
    if into:
        el = _match(s, into)
        if el is None:
            s["events"].append(f"miss:{into.lower()[:40]}")
            return "could not find " + into
        _click(s, el)
    return _type(s, args)


def _connect(s, args):
    s["events"].append("connect_browser")
    return "connected"


_HANDLERS = {"read_page": _read_page, "web_click": _click_target, "web_type": _web_type,
             "connect_browser": _connect,
             "see": lambda s, a: _see(s), "click_index": _click_index,
             "click": _click_target, "type_text": _type, "press_key": _press,
             "clear_field": _clear, "scroll": _scroll, "open_app": _open_app}


def call(name, args):
    """Run one screen tool against the scene. Returns the tool's text reply."""
    with _lock:
        s = _S["scene"]
        if s is None:
            return "no simulated screen is loaded"
        return _HANDLERS[name](s, args or {})
