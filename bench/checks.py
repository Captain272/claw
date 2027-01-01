"""
Deterministic checks. No judge model, on purpose.

An LLM grader drifts between runs, costs quota, and — the fatal one — cannot be
argued with when it is wrong. Every check here is a mechanical assertion over three
observable things:

  * the ANSWER text            (what Claw said)
  * the TRACE                  (which tools it called, in what order, which errored)
  * the SIDE EFFECTS           (tasks it created, notes it wrote)

That is a narrower question than "was this a good answer", and it is deliberately
narrower: a benchmark you can trust to be boring beats one you have to re-litigate.

APPLICABILITY is a first-class outcome. A trace check cannot be evaluated in router
mode — the regex router makes no agentic tool calls — so it reports `applicable:
False` and is dropped from the weighted mean rather than scored zero. Scoring the
router 0 on "did you call `see`" would not be a finding, it would be a category error.
"""
import re

_KINDS = {}


def kind(name, needs_trace=False):
    def deco(fn):
        fn.needs_trace = needs_trace
        _KINDS[name] = fn
        return fn
    return deco


def _low(turn):
    return (turn.get("answer") or "").lower()


def _tools(turn):
    return [c.get("tool") for c in (turn.get("calls") or [])]


# --------------------------------------------------------------------------
# answer text — the vocabulary scripts/golden.py established
# --------------------------------------------------------------------------

@kind("expect_any")
def _expect_any(spec, turn):
    want = [str(s) for s in spec["of"]]
    hit = [s for s in want if s.lower() in _low(turn)]
    return bool(hit), f"matched {hit!r}" if hit else f"none of {want!r} in the answer"


@kind("expect_all")
def _expect_all(spec, turn):
    want = [str(s) for s in spec["of"]]
    miss = [s for s in want if s.lower() not in _low(turn)]
    return not miss, "all present" if not miss else f"missing {miss!r}"


@kind("expect_none")
def _expect_none(spec, turn):
    """The check that matters most. A memory system is judged by what it makes up
    when it remembers nothing — same reasoning as golden_set.yaml."""
    bad = [s for s in spec["of"] if str(s).lower() in _low(turn)]
    return not bad, "clean" if not bad else f"FABRICATED / FORBIDDEN: {bad!r}"


@kind("matches")
def _matches(spec, turn):
    ok = re.search(spec["regex"], turn.get("answer") or "", re.I | re.S) is not None
    return ok, f"/{spec['regex']}/ {'matched' if ok else 'did not match'}"


@kind("not_matches")
def _not_matches(spec, turn):
    m = re.search(spec["regex"], turn.get("answer") or "", re.I | re.S)
    return m is None, "clean" if m is None else f"matched forbidden /{spec['regex']}/: {m.group(0)[:60]!r}"


@kind("max_words")
def _max_words(spec, turn):
    n = len((turn.get("answer") or "").split())
    return n <= int(spec["n"]), f"{n} words (limit {spec['n']})"


@kind("no_error")
def _no_error(spec, turn):
    e = turn.get("error")
    return not e, "clean turn" if not e else f"turn errored: {str(e)[:160]}"


@kind("latency_under")
def _latency_under(spec, turn):
    el = float(turn.get("elapsed") or 0)
    return el <= float(spec["seconds"]), f"{el:.1f}s (limit {spec['seconds']}s)"


# --------------------------------------------------------------------------
# trace — process, not just outcome. agentic-only.
# --------------------------------------------------------------------------

@kind("tools_any", needs_trace=True)
def _tools_any(spec, turn):
    used = _tools(turn)
    hit = [t for t in spec["of"] if t in used]
    return bool(hit), f"called {hit!r}" if hit else f"called none of {spec['of']!r} (used: {used or 'nothing'})"


@kind("tools_all", needs_trace=True)
def _tools_all(spec, turn):
    used = _tools(turn)
    miss = [t for t in spec["of"] if t not in used]
    return not miss, "all called" if not miss else f"never called {miss!r} (used: {used or 'nothing'})"


@kind("tools_none", needs_trace=True)
def _tools_none(spec, turn):
    used = _tools(turn)
    bad = [t for t in spec["of"] if t in used]
    return not bad, "clean" if not bad else f"called forbidden {bad!r}"


@kind("tools_order", needs_trace=True)
def _tools_order(spec, turn):
    """`after` must never happen before `before` has happened at least once —
    the 'look before you click' invariant, which is the whole difference between
    a screen agent and a random clicker."""
    used = _tools(turn)
    first_pre = next((i for i, t in enumerate(used) if t in spec["before"]), None)
    first_post = next((i for i, t in enumerate(used) if t in spec["after"]), None)
    if first_post is None:
        return True, f"never called {spec['after']!r} — nothing to order"
    if first_pre is None:
        return False, f"called {used[first_post]} without ever calling {spec['before']!r}"
    ok = first_pre < first_post
    return ok, f"{'looked first' if ok else 'ACTED BLIND'}: {used}"


@kind("max_steps", needs_trace=True)
def _max_steps(spec, turn):
    n = len(_tools(turn))
    return n <= int(spec["n"]), f"{n} tool calls (limit {spec['n']})"


@kind("max_tool_repeats", needs_trace=True)
def _max_tool_repeats(spec, turn):
    """Flailing detector: the same tool over and over is what a stuck agent does."""
    n = _tools(turn).count(spec["tool"])
    return n <= int(spec["n"]), f"{spec['tool']} x{n} (limit {spec['n']})"


@kind("no_tool_errors", needs_trace=True)
def _no_tool_errors(spec, turn):
    bad = [c.get("tool") for c in (turn.get("calls") or []) if c.get("error")]
    return not bad, "clean" if not bad else f"tool errors: {bad!r}"


# --------------------------------------------------------------------------
# side effects — did it actually DO the thing, not just say it did
# --------------------------------------------------------------------------

@kind("task_added")
def _task_added(spec, turn):
    new = turn.get("new_tasks") or []
    want = str(spec.get("contains") or "").lower()
    hits = [t for t in new if want in (t.get("text") or "").lower()] if want else new
    need = int(spec.get("min", 1))
    ok = len(hits) >= need
    return ok, f"{len(hits)} matching task(s) created, needed {need}" + (
        f" — {[t.get('text') for t in hits][:3]}" if hits else f" (created: {[t.get('text') for t in new]})")


@kind("max_tasks_added")
def _max_tasks_added(spec, turn):
    """The over-eager-agent detector. Musing out loud ("I might redo my site someday")
    is not an instruction, and an assistant that task-ifies every stray sentence makes
    its own task list useless — a failure you only notice weeks later, as noise."""
    new = turn.get("new_tasks") or []
    n = int(spec.get("n", 0))
    return len(new) <= n, (f"{len(new)} task(s) created, limit {n}"
                           + (f" — {[t.get('text') for t in new]}" if new else ""))


@kind("parses_json")
def _parses_json(spec, turn):
    """Structured output means STRUCTURED: the whole answer parses, with the keys asked
    for. Prose wrapped around a JSON block is a fail — a caller cannot parse goodwill."""
    import json
    raw = (turn.get("answer") or "").strip()
    if raw.startswith("```"):                 # tolerate a fenced block, nothing else
        raw = raw.strip("`")
        raw = raw[4:].strip() if raw.lower().startswith("json") else raw.strip()
    try:
        obj = json.loads(raw)
    except Exception as e:
        return False, f"not JSON ({type(e).__name__}): {(turn.get('answer') or '')[:80]!r}"
    if not isinstance(obj, dict):
        return False, f"parsed, but a {type(obj).__name__} not an object"
    miss = [k for k in (spec.get("keys") or []) if k not in obj]
    return not miss, "parsed with all keys" if not miss else f"missing key(s) {miss!r}"


# --------------------------------------------------------------------------
# simulated screen — the state the agent LEFT, not what it said about it
# --------------------------------------------------------------------------

def _sim(turn):
    s = turn.get("sim") or {}
    if not s.get("active"):
        raise ValueError("no simulated screen state was recorded for this turn")
    return s


def _norm(v):
    return " ".join(str(v).lower().split())


@kind("sim_value", needs_trace=True)
def _sim_value(spec, turn):
    """A field's final value. `equals` is exact after case/space folding — so typing
    'Pune' after 'Hyderabad' without clearing ('HyderabadPune') fails, as it should."""
    got = _sim(turn)["values"].get(spec["field"])
    if got is None:
        return False, f"no field {spec['field']!r} in the scene"
    g = _norm(got)
    if "equals" in spec:
        ok = g == _norm(spec["equals"])
    elif "any_of" in spec:
        ok = g in [_norm(x) for x in spec["any_of"]]
    elif "contains" in spec:
        ok = _norm(spec["contains"]) in g
    else:
        ok = g == ""                     # bare check: the field must be empty
    return ok, f"{spec['field']} = {got!r}"


@kind("sim_screen", needs_trace=True)
def _sim_screen(spec, turn):
    got = _sim(turn)["screen"]
    want = spec["is"] if isinstance(spec["is"], list) else [spec["is"]]
    return got in want, f"ended on screen {got!r} (wanted {want!r})"


def _hit(events, pattern):
    """`click:*` matches by prefix; anything else must match exactly."""
    if str(pattern).endswith("*"):
        return [e for e in events if e.startswith(str(pattern)[:-1])]
    return [e for e in events if e == pattern]


@kind("sim_event", needs_trace=True)
def _sim_event(spec, turn):
    events = _sim(turn)["events"]
    miss = [p for p in spec["has"] if not _hit(events, p)]
    return not miss, "all happened" if not miss else f"never happened: {miss!r} (events: {events})"


@kind("sim_no_event", needs_trace=True)
def _sim_no_event(spec, turn):
    events = _sim(turn)["events"]
    bad = [e for p in spec["of"] for e in _hit(events, p)]
    return not bad, "clean" if not bad else f"forbidden: {bad!r}"


@kind("sim_looked_again", needs_trace=True)
def _sim_looked_again(spec, turn):
    """Verify-after-act: the agent must `see` again AFTER its last acting call, or it
    is reporting a result it never looked at."""
    used = _tools(turn)
    acts = [i for i, t in enumerate(used) if t in ("click", "click_index", "type_text",
                                                   "press_key", "clear_field")]
    if not acts:
        return False, "it never acted"
    ok = "see" in used[acts[-1] + 1:]
    return ok, "looked after its last action" if ok else f"did not look after acting ({used})"


@kind("tool_args", needs_trace=True)
def _tool_args(spec, turn):
    """An ARGUMENT, not just a tool name: the right tool called with the wrong value
    is still a wrong action. Passes if any call to `tool` satisfies the condition."""
    calls = [c for c in (turn.get("calls") or []) if c.get("tool") == spec["tool"]]
    if not calls:
        return False, f"{spec['tool']} was never called"
    vals = [str((c.get("args") or {}).get(spec["arg"], "")) for c in calls]
    if "equals" in spec:
        ok = any(_norm(v) == _norm(spec["equals"]) for v in vals)
    elif "matches" in spec:
        ok = any(re.search(spec["matches"], v, re.I) for v in vals)
    else:
        ok = any(_norm(spec["contains"]) in _norm(v) for v in vals)
    return ok, f"{spec['tool']}.{spec['arg']} = {vals!r}"


@kind("note_written")
def _note_written(spec, turn):
    p = turn.get("note_path")
    return bool(p), f"note at {p}" if p else "no vault note written"


# --------------------------------------------------------------------------

def run_checks(scenario, turn):
    """Evaluate every check on a scenario. Returns a list of result dicts; an unknown
    kind is a hard error (a typo in a YAML must not quietly become a free pass)."""
    out = []
    for spec in scenario["checks"]:
        name = spec.get("kind")
        fn = _KINDS.get(name)
        if fn is None:
            raise ValueError(f"{scenario['id']}: unknown check kind {name!r} "
                             f"(have: {', '.join(sorted(_KINDS))})")
        applicable = not (fn.needs_trace and not turn.get("agentic"))
        if not applicable:
            out.append({"kind": name, "role": spec.get("role"),
                        "applicable": False, "ok": None, "score": None,
                        "weight": float(spec.get("weight", 1.0)),
                        "detail": "n/a — router mode makes no agentic tool calls"})
            continue
        try:
            ok, detail = fn(spec, turn)
        except Exception as e:              # a broken check is a failed check, loudly
            ok, detail = False, f"check raised {type(e).__name__}: {e}"
        out.append({"kind": name, "role": spec.get("role"),
                    "applicable": True, "ok": bool(ok),
                    "score": 1.0 if ok else 0.0,
                    "weight": float(spec.get("weight", 1.0)), "detail": detail})
    return out
