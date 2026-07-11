"""
The orchestrator: pick a lane, run it, persist to memory, return a reply.

  fast     -> direct OpenRouter chat (quick reasoning), grounded in personal context.
  research -> OpenRouter web-grounded model (built-in web search, fast, cited).
              Persists a linked note into the Obsidian vault. This is the Phase A
              spine: voice -> research -> save to Obsidian.
  agent    -> OpenClaw agent turn, submitted as a BACKGROUND job (core.jobs):
              immediate spoken ack + job_id; completion is announced via
              notification + speech + vault note.
  status   -> "what are my agents doing?" — spoken summary of the job registry.
  guide    -> step-by-step walkthrough grounded in the live screen, with each step's
              UI target located on screen (returned as `targets`).

ON-SCREEN LANES (screen / guide / point) — OS-grounded, not pixel-guessed.
Their system prompts carry `context.screen_block()`: the frontmost app, window
title, browser URL and the focused window's REAL interactive elements, read from
NSWorkspace + the macOS Accessibility API (core/screen.py). The screenshot still
goes along — AX knows names and frames, vision reads canvases and images.

  RESPONSE CONTRACT — highlight targets (the Electron overlay draws these)

    targets: [                     # ordered; best/first step first. May be absent
      {                            # or [] when nothing was located.
        "x": int, "y": int,        # SCREEN POINTS, top-left origin. AX hit -> the
                                   #   element CENTER; vision hit -> the raw point.
        "w": int, "h": int,        # OPTIONAL — present ONLY when a real AX frame is
                                   #   known. Overlay draws a tight BOX when it has
                                   #   w/h, and falls back to a pulsing RING without.
        "label": str,              # optional — caption ("Merge pull request")
        "kind": "ax" | "vision",   # optional — how it was located
        "step": int                # optional — guide lane: the step number, so the
      },                           #   overlay can number a sequence 1..n
      ...
    ]
    point: {"x": int, "y": int}    # BACK-COMPAT — always the first target, kept so
                                   #   older clients keep working. New clients should
                                   #   read `targets` and fall back to `point`.

The point lane additionally returns `target` (the single actuated target, with the
mouse action taken); that key is unchanged apart from gaining w/h/kind.
"""
import re

from . import config, context, fast, jobs, memory, openclaw, think

_SAVE_INTENT = re.compile(
    r"\b(research|look up|find out|save this|remember|note that|write.*note|dig into)\b",
    re.IGNORECASE,
)


def _quota_reply(exc, route="fast"):
    """
    One honest sentence when the Claude subscription is dry AND every fallback
    provider failed (fast.chat only raises ClaudeQuotaError after exhausting the
    chain). Error text must never be spoken as if it were an answer.
    """
    reset = getattr(exc, "reset", None)
    msg = ("I'm out of Claude quota right now — try again after the reset at "
           f"{reset}.") if reset else \
          "I'm out of Claude quota right now — try again after the reset."
    return {"route": route, "answer": msg, "speak": msg, "note_path": None}


def classify(query):
    """Return lane name: point, status, capture, recall, guide, think, agent, research, or fast."""
    c = config.load()
    low = query.lower()
    # point/click is an on-screen action — decide it before the text lanes
    for trig in c.get("point_triggers", []):
        if trig in low:
            return "point"
    if re.search(r"\btype\b.+\b(in|into)\b", low):   # "type X in/into the Y field"
        return "point"
    # agent status beats recall/agent ("what are my agents doing" would hit
    # recall's "what are my" otherwise)
    for trig in c.get("agent_status_triggers", []):
        if trig in low:
            return "status"
    # capture + recall win over agent/research (a second-brain ask, not a web/tool ask)
    for trig in c.get("capture_triggers", []):
        if trig in low:
            return "capture"
    for trig in c.get("recall_triggers", []):
        if trig in low:
            return "recall"
    # guide/tutor before agent+research ("walk me through running X" must not
    # fall into the agent lane via its "run" trigger)
    for trig in c.get("guide_triggers", []):
        if trig in low:
            return "guide"
    # think before agent/research — deeper reasoning with tools, still synchronous
    for trig in c.get("think_triggers", []):
        if trig in low:
            return "think"
    for trig in c.get("agent_triggers", []):
        if trig in low:
            return "agent"
    for trig in c.get("research_triggers", []):
        if trig in low:
            return "research"
    # no trigger matched: for longer queries, let the local llama-server break
    # the tie (config `lane_classifier_url`; silently skipped when off/down)
    if len(low.split()) > 6:
        picked = _llm_tiebreak(query)
        if picked:
            return picked
    return "fast"


_CONFUSED_RE = re.compile(
    r"^(i'?m not sure (what|i understand)|i don'?t (understand|follow)|"
    r"could you (clarify|rephrase|repeat)|sorry,? (i|what)|what do you mean)",
    re.IGNORECASE,
)


def _readback_speak(query, speak_txt):
    """
    STT correction loop (config-gated, off by default): when the reply opens
    with a confusion signal, prepend the transcript readback so the user hears
    what Claw thought they said ("Vot is 2 plus 2" mishears become audible).
    """
    if config.get("stt_readback") and _CONFUSED_RE.match(speak_txt.strip()):
        return f"You asked: {query}. {speak_txt}"
    return speak_txt


def _llm_tiebreak(query):
    """
    One-token lane classification via the local llama-server (zero cloud,
    ~100ms) for triggerless queries. Disabled unless `lane_classifier_url` is
    set; skips silently when the server isn't up — keyword result stands.
    """
    url = config.get("lane_classifier_url")
    if not url:
        return None
    lanes = ("recall", "guide", "think", "agent", "research", "fast")
    try:
        import requests
        r = requests.post(
            str(url).rstrip("/") + "/v1/chat/completions",
            json={"model": "local", "max_tokens": 4, "temperature": 0,
                  "messages": [
                      {"role": "system", "content":
                       "Classify the user's voice query into exactly one lane. "
                       "Reply with only the lane word.\nLanes: recall (asks about "
                       "their own saved notes/decisions), guide (wants a walkthrough "
                       "of software on screen), think (wants deep reasoning or an "
                       "investigation), agent (wants an action performed: send/"
                       "schedule/automate), research (wants current web facts), "
                       "fast (everything else)."},
                      {"role": "user", "content": query}]},
            timeout=1.0)
        word = (r.json()["choices"][0]["message"]["content"]
                .strip().lower().split()[0].strip(".,!"))
        return word if word in lanes else None
    except Exception:
        return None


def _title_from(query):
    t = query.strip()
    # strip a leading research verb
    t = re.sub(r"^(research|look up|find out about|find|tell me about|what is|what's|who is)\s+",
               "", t, flags=re.IGNORECASE)
    # strip a trailing save/persist command phrase
    t = re.sub(r"\s+(and\s+)?(save|note|remember)\s+(it|this|that)?.*$", "",
               t, flags=re.IGNORECASE)
    t = t.strip(" ?.!").strip()
    return (t[:1].upper() + t[1:]) if t else query.strip()[:60]


def _wants_screen(query):
    low = query.lower()
    return any(t in low for t in config.get("screen_triggers", []))


def answer(query, save=None, image_path=None, history=None, lane=None):
    """
    Run the query end-to-end.
    Returns {route, answer, speak, note_path} (+ lane extras: job_id, point, …).
      * answer    -> full text
      * speak     -> short spoken summary (for TTS)
      * note_path -> path if a vault note was written, else None
    `image_path` -> a screenshot of the active screen; used only when the query
                    references the screen ("this", "on screen", "explain this").
    `history`    -> prior conversation turns [{role, content}] for companion mode.
    `lane`       -> force a lane, bypassing classify() (wake mode's "claw agent …").
    """
    forced, lane = lane is not None, (lane or classify(query))

    # Screen-context lane: the question is about what's visible -> answer it from the
    # OS context + the screenshot. Skipped when a lane is forced ("claw agent …"), and
    # skipped for point/guide: those are MORE specific on-screen intents that do their
    # own screen grounding, and "walk me through THIS" must still reach the guide lane.
    if not forced and _wants_screen(query) and lane not in ("point", "guide"):
        result = _screen(query, image_path)
        if result:
            return result
        # no screenshot AND no OS context (or the model failed) -> fall through

    if lane == "point":
        return _point(query, image_path)
    if lane == "status":
        return _agent_status()
    if lane == "capture":
        return _capture(query)
    if lane == "recall":
        return _recall(query, history=history)
    if lane == "guide":
        return _guide(query, image_path)
    if lane == "research":
        return _research(query, save)
    if lane == "think":
        return _think(query, history=history)
    if lane == "agent":
        return _agent(query)

    # fast path — degrade to research, then agent, if the direct model call fails
    sys = context.system_prompt(query)
    if history:
        sys += ("\n\nThis is an ongoing spoken conversation — keep replies short and natural, "
                "reference earlier turns when relevant, and don't repeat yourself.")
    try:
        full = fast.chat(system=sys, user=query, history=history)
        return {"route": "fast", "answer": full,
                "speak": _readback_speak(query, _split_summary(full)[1]),
                "note_path": None}
    except fast.ClaudeQuotaError as e:
        return _quota_reply(e)  # everything (CLI + keyed chain) is dry — say so
    except Exception:
        return _research(query, save, route_label="fast->research-fallback")


def answer_stream(query, save=None, image_path=None, history=None, lane=None):
    """
    Streaming variant of answer() for the fast conversational lane: yields
    ("delta", text) chunks as the model generates, then ("final", result-dict).
    Every other lane — and any fast-path failure before text arrived — falls
    back to the blocking answer() and yields a single ("final", result), so
    callers never need lane-specific logic.
    """
    resolved = lane or classify(query)
    # A screen ask is no longer gated on having a screenshot — the OS context alone
    # can answer it (core/screen.py) — so it can't be streamed even without an image.
    # Mirrors the precedence in answer(): point/guide keep their own lanes.
    screen_ask = (lane is None and _wants_screen(query)
                  and resolved not in ("point", "guide"))
    streamable = resolved in ("fast", "think") and not screen_ask
    if not streamable:
        yield ("final", answer(query, save=save, image_path=image_path,
                               history=history, lane=lane))
        return

    if resolved == "think":
        sys = think.system_prompt(query)
        if history:
            sys += ("\n\nThis is an ongoing spoken conversation — reference earlier "
                    "turns when relevant.")
    else:
        sys = context.system_prompt(query)
        if history:
            sys += ("\n\nThis is an ongoing spoken conversation — keep replies short and natural, "
                    "reference earlier turns when relevant, and don't repeat yourself.")
    chunks = []
    # NB: the think-lane ack is NOT yielded here — /listen's NDJSON emits a
    # {"type":"meta","think_ack":…} line that the companion speaks immediately;
    # blocking callers get the ack via tts.speak inside _think().
    stream_fn = fast.think_stream if resolved == "think" else fast.chat_stream
    try:
        for delta in stream_fn(system=sys, user=query, history=history):
            chunks.append(delta)
            yield ("delta", delta)
    except fast.ClaudeQuotaError as e:
        if not chunks:
            yield ("final", _quota_reply(e, route=resolved))
            return
    except Exception:
        pass
    full = "".join(chunks).strip()
    if not full:
        if resolved == "think":
            yield ("final", _think(query, history=history, ack=False))
        else:
            yield ("final", _research(query, save, route_label="fast->research-fallback"))
        return
    yield ("final", {"route": resolved, "answer": full,
                     "speak": _readback_speak(query, _split_summary(full)[1]),
                     "note_path": None})


_CAPTURE_STRIP = re.compile(
    r"^(remember that|note that|save this[:,]?|keep in mind that|keep in mind|"
    r"for the record[:,]?|make a note( that)?|don'?t forget that|don'?t forget|jot down)\s+",
    re.IGNORECASE,
)


_TYPE_IN_RE = re.compile(r"\btype\s+(?:in\s+)?(?:the\s+)?(.+?)\s+(?:in|into)\s+(.+)$", re.IGNORECASE)


def _screen(query, image_path=None):
    """
    Screen lane: answer a question about what's in front of the user.

    Grounded in the OS first (active app, window title, browser URL, real AX
    elements — context.screen_block()) and in the screenshot second. That order is
    the whole point: "what app am I looking at?" is now a FACT read from NSWorkspace,
    not a guess from pixels, and it's answerable even with no screenshot at all
    (the /ask path sends none).

    Returns None when there's nothing to work with (no image AND no OS context) or
    the model call fails — the caller then falls through to the normal lanes.
    """
    block = context.screen_block()
    if not image_path and not block:
        return None
    sys = context.with_screen(context.system_prompt(query))
    if image_path:
        sys += (
            "\n\nThe user is asking about what's on their screen (screenshot attached). "
            "Name the app and the site/document by their REAL names from the context "
            "block above — don't guess them from the pixels. Answer for speech: "
            "concise, no markdown headers."
        )
    else:
        sys += (
            "\n\nThe user is asking about what's on their screen. You have no "
            "screenshot — answer from the context block above, which is read live "
            "from macOS and is authoritative. If it can't answer the question, say "
            "what you can see (the app, window and URL) and that you'd need to look "
            "at the screen for more. Answer for speech: concise, no markdown headers."
        )
    try:
        full = (fast.vision_chat(sys, query, image_path) if image_path
                else fast.chat(system=sys, user=query))
    except Exception:
        return None
    _b, speak = _split_summary(full)
    return {"route": "screen", "answer": full, "speak": speak, "note_path": None}


def _with_targets(result, targets):
    """
    Attach the overlay contract to a lane result: `targets` (rich, ordered) plus
    `point` (the first target's x/y — back-compat for clients that only read that).
    See the RESPONSE CONTRACT block at the top of this module.
    """
    result["targets"] = targets or []
    result["point"] = ({"x": targets[0]["x"], "y": targets[0]["y"]} if targets else None)
    return result


def _point(query, image_path=None):
    """Look at the screen and move/click/type at a target (AX first, vision fallback)."""
    from . import pointer
    low = query.lower()
    double = "double click" in low or "double-click" in low
    click = double or any(w in low for w in ("click", "press", "tap", "fill in", "type in"))
    type_text = None
    m = _TYPE_IN_RE.search(query)
    instruction = query
    if m:
        type_text, instruction = m.group(1).strip(), m.group(2).strip()
        click = True
    try:
        r = pointer.point_to(instruction, image_path=image_path,
                             click=click, double=double, type_text=type_text)
    except Exception as e:
        r = {"found": False, "error": str(e)}
    if not r.get("found"):
        msg = "I couldn't find that on your screen." if "not found" in str(r.get("error", "")) \
              else f"Screen control isn't ready: {r.get('error')}"
        return _with_targets(
            {"route": "point", "answer": msg, "speak": msg, "note_path": None}, [])
    verb = {"move": "pointing at", "click": "clicked", "doubleclick": "double-clicked"}.get(
        r["action"].split("+")[0], "acted on")
    spoken = f"{verb} {r['label']}" + (" and typed that in." if "type" in r["action"] else ".")
    # the actuated target doubles as the overlay target — with a real w/h when the
    # Accessibility tree resolved it (-> a tight box instead of a ring)
    t = {k: r[k] for k in ("x", "y", "w", "h", "label", "kind") if k in r}
    return _with_targets(
        {"route": "point", "answer": spoken, "speak": spoken, "note_path": None,
         "target": r},
        [t])


def _agent(query):
    """
    Agent lane, non-blocking: submit the OpenClaw agent turn as a background job
    and ack immediately. Completion is announced by core.jobs (notification +
    speech + vault note). Status asks land here too when the lane was forced
    ("claw agent status") — answer from the registry instead of spawning a job.
    """
    low = query.lower()
    if any(t in low for t in config.get("agent_status_triggers", [])):
        return _agent_status()
    job_id = jobs.submit(query)
    msg = "On it — I'll work on that in the background and let you know."
    return {"route": "agent", "answer": msg, "speak": msg, "note_path": None,
            "job_id": job_id}


def _agent_status():
    """Spoken summary of the background job registry ("what are my agents doing?")."""
    s = jobs.status_summary()
    return {"route": "status", "answer": s, "speak": s, "note_path": None,
            "jobs": jobs.list_jobs()}


_STEP1_RE = re.compile(r"^\s*(?:step\s*)?1\s*[.):\-]\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_STEP_RE = re.compile(r"^\s*(?:step\s*)?(\d+)\s*[.):\-]\s*(.+)$", re.IGNORECASE | re.MULTILINE)


def _first_step(steps_text):
    """Pull step 1 out of a numbered plan (fallback: first non-empty line)."""
    m = _STEP1_RE.search(steps_text or "")
    if m:
        return m.group(1).strip()
    for line in (steps_text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def _numbered_steps(steps_text):
    """[(n, text)] for every numbered step in the plan, in order."""
    return [(int(n), t.strip()) for n, t in _STEP_RE.findall(steps_text or "")]


def _guide_targets(steps, image_path):
    """
    Locate each step's UI element -> the ordered `targets` list for the overlay.

    Every step is resolved against the SAME AX element snapshot (one tree walk),
    so a 5-step plan can be boxed for the price of one — and each hit carries a
    real w/h. Only when AX resolves NOTHING do we spend a vision call, and only
    for step 1 (the vision model returns a bare point, hence no w/h -> ring).
    """
    from . import pointer, screen
    out = []
    try:
        elements = screen.ui_elements()
    except Exception:
        elements = []

    if elements:
        for n, text in _numbered_steps(steps)[:6]:
            hits = pointer.ax_targets(text, max_n=1, elements=elements)
            if hits:
                h = hits[0]
                out.append({"x": h["x"], "y": h["y"], "w": h["w"], "h": h["h"],
                            "label": h["label"], "kind": "ax", "step": n})
    if out:
        return out

    # no AX tree (canvas / Electron / no permission) -> vision, step 1 only
    first = _first_step(steps)
    if not (first and image_path):
        return []
    try:
        hits = pointer.vision_targets(first, image_path)
    except Exception:
        return []
    if not hits:
        return []
    h = hits[0]
    return [{"x": h["x"], "y": h["y"], "label": h.get("label", ""),
             "kind": "vision", "step": 1}]


def _guide(query, image_path=None):
    """
    Guide/tutor lane: a numbered step-by-step plan grounded in what's actually on
    screen — the OS context block (app/window/URL + real AX controls) plus the live
    screenshot — with EVERY step's UI target returned in `targets` (and the first
    one mirrored into `point` for back-compat). AX targets carry a real w/h, so the
    overlay boxes the actual control instead of ringing a guessed pixel.
    Degrades to a plain step list (targets=[]) when there's no screen access.
    """
    from . import pointer
    image_path = image_path or pointer.screenshot()

    base = context.with_screen(context.system_prompt(query))
    steps = None
    if image_path:
        sys = base + (
            "\n\nThe user wants to be walked through a task. A screenshot of their "
            "current screen is attached, and the context block above lists the app, "
            "URL and the REAL controls in the focused window — ground the plan in "
            "those, and name UI elements exactly as they are labelled there. "
            "Reply with a numbered step-by-step plan of 3-6 SHORT steps (one sentence "
            "each, speech-friendly, no markdown headers), starting from their current "
            "screen. Step 1 must name the exact UI element to act on first."
        )
        try:
            steps = fast.vision_chat(sys, query, image_path)
        except Exception:
            steps = None

    targets = _guide_targets(steps, image_path) if steps else []

    if not steps:  # no screenshot (or vision failed) -> plain step list
        sys = base + (
            "\n\nThe user wants to be walked through a task. Reply with a numbered "
            "step-by-step plan of 3-6 SHORT steps (one sentence each, speech-friendly, "
            "no markdown headers)."
        )
        try:
            steps = fast.chat(system=sys, user=query)
        except fast.ClaudeQuotaError as e:
            return _quota_reply(e, route="guide")
        except Exception:
            msg = "I couldn't put a walkthrough together just now."
            return _with_targets(
                {"route": "guide", "answer": msg, "speak": msg, "note_path": None}, [])
        targets = _guide_targets(steps, image_path)

    first = _first_step(steps)
    speak = f"Step one: {first}" if first else _split_summary(steps)[1]
    if len(speak) > 240:
        speak = speak[:239] + "…"
    return _with_targets(
        {"route": "guide", "answer": steps, "speak": speak, "note_path": None},
        targets)


def _think(query, history=None, ack=True):
    """
    Think lane — agentic reasoning via the CLI (Read/WebSearch tools), 10–30s.
    Falls back to web-grounded chat if tools fail. The ack is spoken server-side
    immediately (blocking callers: hotkey trigger, in-process companion); the
    streaming path yields it as the first delta instead.
    """
    if ack:
        from . import tts
        try:
            tts.speak(str(config.get("think_ack", "Let me think about that.")))
        except Exception:
            pass
    sys = think.system_prompt(query)
    if history:
        sys += ("\n\nThis is an ongoing spoken conversation — reference earlier "
                "turns when relevant.")
    try:
        full = fast.think(system=sys, user=query, history=history)
    except fast.ClaudeQuotaError as e:
        return _quota_reply(e, route="think")
    except Exception:
        # last resort: fast chat without tools
        try:
            full = fast.chat(system=sys, user=query, history=history)
        except fast.ClaudeQuotaError as e:
            return _quota_reply(e, route="think")
        except Exception:
            full = "I couldn't work through that just now — try again in a moment."
    body, speak = _split_summary(full)
    return {
        "route": "think",
        "answer": full,
        "speak": speak,
        "note_path": None,
        "think_ack": "Let me think about that.",
    }


def _capture(query):
    """Store a durable fact stated by the user. No web, no LLM — just remember it."""
    fact = _CAPTURE_STRIP.sub("", query.strip()).strip()
    if not fact:
        return {"route": "capture", "answer": "", "speak": "What should I remember?",
                "note_path": None}
    path = memory.capture_fact(fact)
    speak = "Got it, I'll remember that."
    return {"route": "capture", "answer": f"Saved: {fact}", "speak": speak,
            "note_path": str(path)}


def _recall(query, history=None):
    """
    Answer from the user's own memory: the live conversation + vault notes + synced
    OpenClaw memory. No web. In companion mode the recent conversation is a source too,
    so "what did I just say" works.
    """
    block, titles = memory.context_block(query, limit=5)
    convo = "\n".join(f"{m['role']}: {m['content']}" for m in (history or [])[-8:])
    if not block and not convo:
        return {"route": "recall",
                "answer": "I don't have anything in your notes about that.",
                "speak": "I don't have anything in your notes about that yet.",
                "note_path": None}
    sources = ""
    if convo:
        sources += "=== RECENT CONVERSATION ===\n" + convo + "\n\n"
    if block:
        sources += "=== YOUR NOTES ===\n" + block
    sys = (
        context.system_prompt(query)
        + "\n\nAnswer from the recent conversation and the user's own notes below. "
        "For 'what did I just say' type questions, use the conversation. "
        "If neither covers it, say so — don't use outside knowledge or invent details. "
        "Cite note titles in [[brackets]] when you use a note. "
        "Answer for speech: concise, no markdown headers. End with a 'SUMMARY:' line.\n\n"
        + sources
    )
    try:
        full = fast.chat(system=sys, user=query, history=history)
    except fast.ClaudeQuotaError as e:
        return _quota_reply(e, route="recall")
    except Exception:
        full = "I couldn't reach the model to read your notes just now."
    _b, speak = _split_summary(full)
    return {"route": "recall", "answer": full, "speak": speak, "note_path": None,
            "sources": titles}


def _research(query, save, route_label="research"):
    """Web-grounded research + persist a linked note to the vault."""
    sys = (
        context.system_prompt(query)
        + "\n\nResearch the question using the web. Answer in 3-6 sentences for speech, "
        "no markdown headers. End with one line starting 'SUMMARY:' (one-sentence takeaway)."
    )
    try:
        full = fast.research(system=sys, user=query)
    except fast.ClaudeQuotaError as e:
        # the agent fallback runs on the same dry subscription — don't burn
        # minutes to fail again; speak the honest quota sentence instead
        return _quota_reply(e, route=route_label)
    except Exception:
        # last resort: the slow OpenClaw agent (still returns an answer)
        full = openclaw.agent_turn(query, timeout=config.get("agent_timeout", 180))
        route_label = "research->agent-fallback"

    _body, speak = _split_summary(full)
    note_path = None
    want_save = save if save is not None else bool(_SAVE_INTENT.search(query))
    if want_save:
        path = memory.save_note(
            title=_title_from(query), body=full, links=_suggest_links(query),
            tags=["research"], source="claw-research",
        )
        note_path = str(path)
    return {"route": route_label, "answer": full, "speak": speak, "note_path": note_path}


def _split_summary(text):
    """Pull a 'SUMMARY:' line if present; else summarize to the first sentence(s)."""
    m = re.search(r"SUMMARY:\s*(.+)$", text, re.IGNORECASE | re.MULTILINE)
    if m:
        body = text[:m.start()].strip()
        return body, m.group(1).strip()
    if len(text) <= 320:
        return text, text
    sents = re.split(r"(?<=[.!?])\s+", text)
    return text, " ".join(sents[:2]).strip()


def _suggest_links(query):
    """Cheap graph linking: connect new notes to existing notes that overlap."""
    hits = memory.search(query, limit=3)
    return [h["title"] for h in hits]
