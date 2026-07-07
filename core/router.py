"""
The orchestrator: pick a lane, run it, persist to memory, return a reply.

  fast     -> direct OpenRouter chat (quick reasoning), grounded in personal context.
  research -> OpenRouter web-grounded model (built-in web search, fast, cited).
              Persists a linked note into the Obsidian vault. This is the Phase A
              spine: voice -> research -> save to Obsidian.
  agent    -> full OpenClaw agent turn (local tools / automations / schedules).
              SLOW (claude-cli backend) so it's reserved for action requests, not Q&A.
"""
import re

from . import config, context, fast, memory, openclaw

_SAVE_INTENT = re.compile(
    r"\b(research|look up|find out|save this|remember|note that|write.*note|dig into)\b",
    re.IGNORECASE,
)


def classify(query):
    """Return 'point', 'capture', 'recall', 'agent', 'research', or 'fast'."""
    c = config.load()
    low = query.lower()
    # point/click is an on-screen action — decide it before the text lanes
    for trig in c.get("point_triggers", []):
        if trig in low:
            return "point"
    if re.search(r"\btype\b.+\b(in|into)\b", low):   # "type X in/into the Y field"
        return "point"
    # capture + recall win over agent/research (a second-brain ask, not a web/tool ask)
    for trig in c.get("capture_triggers", []):
        if trig in low:
            return "capture"
    for trig in c.get("recall_triggers", []):
        if trig in low:
            return "recall"
    for trig in c.get("agent_triggers", []):
        if trig in low:
            return "agent"
    for trig in c.get("research_triggers", []):
        if trig in low:
            return "research"
    return "fast"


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


def answer(query, save=None, image_path=None, history=None):
    """
    Run the query end-to-end.
    Returns {route, answer, speak, note_path}.
      * answer    -> full text
      * speak     -> short spoken summary (for TTS)
      * note_path -> path if a vault note was written, else None
    `image_path` -> a screenshot of the active screen; used only when the query
                    references the screen ("this", "on screen", "explain this").
    `history`    -> prior conversation turns [{role, content}] for companion mode.
    """
    # Screen-context lane: question is about what's visible -> look at the screenshot.
    if image_path and _wants_screen(query):
        sys = context.system_prompt(query) + (
            "\n\nThe user is asking about what's on their screen (image attached). "
            "Answer for speech: concise, no markdown headers."
        )
        try:
            full = fast.vision_chat(sys, query, image_path)
            _b, speak = _split_summary(full)
            return {"route": "screen", "answer": full, "speak": speak, "note_path": None}
        except Exception:
            pass  # fall through to normal lanes if vision fails

    lane = classify(query)

    if lane == "point":
        return _point(query, image_path)
    if lane == "capture":
        return _capture(query)
    if lane == "recall":
        return _recall(query, history=history)
    if lane == "research":
        return _research(query, save)
    if lane == "agent":
        full = openclaw.agent_turn(query, timeout=config.get("agent_timeout", 180))
        _body, speak = _split_summary(full)
        return {"route": "agent", "answer": full, "speak": speak, "note_path": None}

    # fast path — degrade to research, then agent, if the direct model call fails
    sys = context.system_prompt(query)
    if history:
        sys += ("\n\nThis is an ongoing spoken conversation — keep replies short and natural, "
                "reference earlier turns when relevant, and don't repeat yourself.")
    try:
        full = fast.chat(system=sys, user=query, history=history)
        return {"route": "fast", "answer": full, "speak": _split_summary(full)[1],
                "note_path": None}
    except Exception:
        return _research(query, save, route_label="fast->research-fallback")


_CAPTURE_STRIP = re.compile(
    r"^(remember that|note that|save this[:,]?|keep in mind that|keep in mind|"
    r"for the record[:,]?|make a note( that)?|don'?t forget that|don'?t forget|jot down)\s+",
    re.IGNORECASE,
)


_TYPE_IN_RE = re.compile(r"\btype\s+(?:in\s+)?(?:the\s+)?(.+?)\s+(?:in|into)\s+(.+)$", re.IGNORECASE)


def _point(query, image_path=None):
    """Look at the screen and move/click/type at a target (clicky's [POINT] trick)."""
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
        return {"route": "point", "answer": msg, "speak": msg, "note_path": None}
    verb = {"move": "pointing at", "click": "clicked", "doubleclick": "double-clicked"}.get(
        r["action"].split("+")[0], "acted on")
    spoken = f"{verb} {r['label']}" + (" and typed that in." if "type" in r["action"] else ".")
    return {"route": "point", "answer": spoken, "speak": spoken, "note_path": None,
            "target": r}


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
    block, titles = memory.context_block(query, limit=4)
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
