"""
Claw Core HTTP server (loopback only).

The voice front-end talks to this:
  GET  /health            -> liveness
  POST /ask    {text}     -> text in, answer out (+ optional spoken reply)
  POST /listen <audio>    -> audio in -> STT -> answer -> spoken reply
  POST /speak  {text}     -> speak text with the core voice (fire-and-forget).
                             The in-window companion drives this per sentence so
                             the whole app shares ONE voice (kokoro) — the
                             renderer no longer owns a browser speech synth.
  POST /speak/stop        -> barge-in: kill in-flight speech
  GET  /speak/status      -> {"speaking": bool}
  GET  /jobs, /jobs/{id}  -> background agent job registry
  GET  /skills            -> the Skills Library (gallery: cards + active flags)
  POST /skills            -> create a skill (.md written to ~/.claw/skills/)
  POST /skills/{name}/activate | /deactivate
                          -> toggle a skill. An ACTIVE skill's body is injected
                             into the system prompt (core/context.py) — it
                             changes real replies, not just a UI switch.
  POST /v1/chat/completions -> OpenAI-compatible bridge onto the local `claude`
                               CLI (subscription auth, no API key). Lets local
                               tools that speak the OpenAI protocol — e.g. the
                               supermemory server's memory agent — run keyless.

Response contract (the Electron side depends on these keys): /ask and /listen
spread the router result, which may include lane extras —
  "point":  {"x": int, "y": int}   guide lane; SCREEN POINTS, not pixels
  "job_id": "<id>"                 agent lane; poll GET /jobs/{id}
  "route":  "guide" | "agent" | "status" | ...

Everything is grounded in personal context and persists research to Obsidian.
"""
import json
import os
import re
import tempfile
import threading
import time
import uuid
import pathlib

from fastapi import FastAPI, Request, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from . import agents, config, fast, integrations, jobs, router, skills, stt, tts

app = FastAPI(title="Claw Core")
# Integration pitches (Connect Gmail / Calendar / Notion / Linear). The routes
# live in core/integrations.py so the registry, its persisted decline/snooze
# state and its endpoints all stay in one file.
app.include_router(integrations.router)
# Saved, re-runnable, schedulable agents (~/.claw/agents/*.md). The router carries
# its own on_startup hook, so including it is also what ARMS the scheduler.
app.include_router(agents.api)

# The in-window companion (renderer) calls this over loopback from a different origin
# (the vite dev server / file://), so allow cross-origin. Loopback-bound anyway.
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)


def _parse_history(raw):
    if not raw:
        return None
    try:
        h = json.loads(raw)
        return h if isinstance(h, list) else None
    except Exception:
        return None


class AskBody(BaseModel):
    text: str
    speak: bool = True
    save: bool | None = None


class SpeakBody(BaseModel):
    text: str
    queue: bool = True     # append to the speech queue (streaming sentences)


@app.get("/health")
def health():
    """Liveness, plus WHICH BRAIN is answering. The brain is in here because a
    benchmark run that mislabels router results as agentic is worse than no
    benchmark — the number looks authoritative and measures the wrong thing."""
    try:
        brain = str(config.get("brain_mode", "router"))
        model = str(config.get("agentic_model", "haiku")) if brain == "agentic" else None
    except Exception:
        brain, model = "unknown", None
    return {"ok": True, "service": "claw-core", "brain": brain, "agentic_model": model}


def _answer_and_speak(text, save=None, image_path=None, history=None):
    """
    Answer AND speak sentence-by-sentence AS THE MODEL GENERATES.

    This is the whole point of the streaming lanes: Claw must start talking on
    the first finished sentence, not after the last one. tts.SentenceSpeaker
    queues each sentence the moment it completes and returns immediately —
    synthesis happens on the TTS worker thread and runs ahead of playback — so
    speech is continuous while the model is still writing.

    Lanes that can't stream (research/agent/screen/...) arrive whole; those speak
    their `speak` summary once, exactly as before. Returns the router result.
    """
    tts.stop()      # new turn: whatever we were saying is stale
    try:
        if router.classify(text) == "think":
            # the think lane takes 10-30s — say the ack NOW, not at the end
            tts.speak(str(config.get("think_ack", "Let me think about that.")), queue=True)
    except Exception:
        pass

    speaker = tts.SentenceSpeaker()
    result = {}
    for kind, payload in router.answer_stream(text, save=save, image_path=image_path,
                                              history=history):
        if kind == "delta":
            speaker.feed(payload)      # speaks each sentence as it completes
        else:
            result = payload
    speaker.flush()
    if not speaker.spoke and result.get("speak"):   # non-streaming lane: say the summary
        tts.speak(result["speak"], queue=True)
    return result


@app.post("/ask")
def ask(body: AskBody):
    try:
        if body.speak:
            result = _answer_and_speak(body.text, save=body.save)
        else:
            result = router.answer(body.text, save=body.save)
    except Exception as e:
        return {"query": body.text, "route": None, "answer": "", "speak": "",
                "note_path": None, "error": str(e)}
    return {"query": body.text, **result}


@app.post("/speak")
def speak_text(body: SpeakBody):
    """
    Speak text with the core voice and return immediately (fire-and-forget).

    queue=true  -> append (streaming sentences play back-to-back, no overlap)
    queue=false -> interrupt whatever is speaking and say this instead

    The in-window companion calls this per streamed sentence; it used to run its
    own browser speechSynthesis, which is why Claw sounded different (and worse)
    in the window than everywhere else.
    """
    try:
        tts.speak(body.text, queue=body.queue)
    except Exception as e:          # a voice turn must never crash the caller
        return {"ok": False, "error": str(e)}
    return {"ok": True, "speaking": tts.is_speaking()}


@app.post("/speak/stop")
def speak_stop():
    """Barge-in — kill in-flight speech and drop anything queued."""
    tts.stop()
    return {"ok": True}


@app.get("/speak/status")
def speak_status():
    """Whether Claw is still talking. /speak enqueues before it returns, so a
    client that polls this right after POSTing can never settle early."""
    return {"speaking": tts.is_speaking()}


@app.get("/audio/devices")
def audio_devices():
    """Every audio device the core can see, for the Settings pickers.

    Note the split: the OUTPUT device is the core's to choose (it owns the voice),
    but the INPUT device is the Electron renderer's — the mic is captured in the
    browser via getUserMedia, so the core only lists inputs for reference.
    """
    return tts.list_devices()


class OutputDeviceBody(BaseModel):
    device: str | None = None      # substring of the device name; None = system default


@app.post("/audio/output")
def audio_output(body: OutputDeviceBody):
    """Choose the speaker Claw talks through. Takes effect on the next utterance
    (the open stream is dropped, not the one mid-sentence)."""
    tts.set_output_device(body.device)
    return {"ok": True, "device": body.device}


@app.post("/listen")
async def listen(
    audio: UploadFile = File(...),
    image: UploadFile = File(None),
    speak: bool = Form(True),
    save: bool | None = Form(None),
    history: str = Form(None),
    stream: bool = Form(False),
):
    suffix = pathlib.Path(audio.filename or "clip.wav").suffix or ".wav"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(await audio.read())
        tmp_path = tmp.name

    image_path = None
    if image is not None:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as itmp:
            itmp.write(await image.read())
            image_path = itmp.name

    # stream=true (in-window companion): NDJSON lines so the client can show +
    # speak the reply WHILE it generates —
    #   {"type":"transcript",...} then {"type":"delta","text":...}* then {"type":"final",...}
    # This handler never speaks: the client owns the cadence and calls POST /speak
    # with each finished sentence as it arrives (same core voice, spoken while the
    # model is still generating).
    if stream:
        hist = _parse_history(history)

        def _line(obj):
            return json.dumps(obj) + "\n"

        def _unlink_all():
            for p in (tmp_path, image_path):
                if p:
                    try:
                        os.unlink(p)
                    except OSError:
                        pass

        # STT must run HERE, not inside the response generator: the generator is
        # iterated on a threadpool thread, and MLX kernels are bound to the
        # thread that warmed them ("There is no Stream(gpu, 0)" otherwise).
        stt_error = None
        try:
            transcript = stt.transcribe(tmp_path)
            if not transcript:
                stt_error = "empty transcript"
        except Exception as e:
            transcript, stt_error = "", f"stt failed: {e}"

        if stt_error:
            _unlink_all()
            err = _line({"type": "final", "transcript": "", "answer": "", "speak": "",
                         "note_path": None, "route": None, "error": stt_error})
            return StreamingResponse(iter([err]), media_type="application/x-ndjson")

        def _ndjson():
            try:
                yield _line({"type": "transcript", "transcript": transcript})
                if router.classify(transcript) == "think":
                    yield _line({"type": "meta",
                                 "think_ack": config.get("think_ack",
                                                         "Let me think about that.")})
                try:
                    for kind, payload in router.answer_stream(
                            transcript, save=save, image_path=image_path, history=hist):
                        if kind == "delta":
                            yield _line({"type": "delta", "text": payload})
                        else:
                            yield _line({"type": "final", "transcript": transcript, **payload})
                except Exception as e:
                    yield _line({"type": "final", "transcript": transcript, "answer": "",
                                 "speak": "", "note_path": None, "route": None,
                                 "error": str(e)})
            finally:
                _unlink_all()

        return StreamingResponse(_ndjson(), media_type="application/x-ndjson")

    try:
        try:
            transcript = stt.transcribe(tmp_path)
        except Exception as e:
            return {"transcript": "", "answer": "", "speak": "", "note_path": None,
                    "route": None, "error": f"stt failed: {e}"}
        if not transcript:
            return {"transcript": "", "answer": "", "speak": "", "note_path": None,
                    "route": None, "error": "empty transcript"}
        try:
            # speak=true (hotkey trigger): speaks each sentence as it generates
            # speak=false: the caller drives POST /speak itself
            if speak:
                result = _answer_and_speak(transcript, save=save, image_path=image_path,
                                           history=_parse_history(history))
            else:
                result = router.answer(transcript, save=save, image_path=image_path,
                                       history=_parse_history(history))
        except Exception as e:
            return {"transcript": transcript, "answer": "", "speak": "",
                    "note_path": None, "route": None, "error": str(e)}
        return {"transcript": transcript, **result}
    finally:
        for p in (tmp_path, image_path):
            if p:
                try:
                    os.unlink(p)
                except OSError:
                    pass


# ---- OpenAI-compatible bridge (keyless, via the local `claude` CLI) ----

def _content_text(content):
    """Flatten an OpenAI message content (str or multi-part list) to plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # [{type: "text", text: ...}, ...]
        return "\n".join(
            p.get("text", "") for p in content
            if isinstance(p, dict) and p.get("type") == "text"
        )
    return "" if content is None else str(content)


def _strip_fences(text):
    """Drop a wrapping markdown code fence — claude often fences JSON replies."""
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
    return t.strip()


def _flatten_convo(messages):
    """OpenAI messages (incl. tool-call turns) -> (system_parts, text convo)."""
    system_parts, convo = [], []
    for m in messages or []:
        role = m.get("role", "user")
        text = _content_text(m.get("content"))
        if role == "system":
            system_parts.append(text)
        elif role == "assistant" and m.get("tool_calls"):
            calls = "; ".join(
                f"{(c.get('function') or {}).get('name')}"
                f"({(c.get('function') or {}).get('arguments', '{}')})"
                for c in m["tool_calls"])
            joined = (text + "\n" if text else "") + f"[called tools: {calls}]"
            convo.append({"role": "assistant", "content": joined})
        elif role == "tool":
            convo.append({"role": "user",
                          "content": f"[tool result {m.get('tool_call_id', '')}]: {text}"})
        else:
            convo.append({"role": role, "content": text})
    return system_parts, convo


_TOOL_META_KEYS = ("name", "tool", "function", "arguments", "args", "parameters",
                   "description", "type", "id")


def _parse_tool_calls(reply):
    """
    Claude's JSON tool-call reply -> OpenAI tool_calls list, or None.
    Tolerant of the shapes claude actually produces: fenced JSON, prose before
    the JSON, several arrays concatenated (first one wins), and arguments
    inlined at the top level ({"name": X, "query": ...}).
    """
    t = _strip_fences(reply)
    starts = [i for i in (t.find("["), t.find("{")) if i >= 0]
    if not starts:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(t[min(starts):])
    except Exception:
        return None
    items = data if isinstance(data, list) else [data]
    calls = []
    for item in items:
        if not isinstance(item, dict):
            return None
        fn = item.get("function") or {}
        name = item.get("name") or item.get("tool") or fn.get("name")
        if not name:
            return None
        args = item.get("arguments", item.get("args",
                        item.get("parameters", fn.get("arguments", None))))
        if args is None:
            # loose shape: argument fields sit beside "name"
            args = {k: v for k, v in item.items() if k not in _TOOL_META_KEYS}
        if not isinstance(args, str):
            args = json.dumps(args)
        calls.append({"id": f"call_{uuid.uuid4().hex[:16]}", "type": "function",
                      "function": {"name": name, "arguments": args}})
    return calls or None


def _bridge_completion(body):
    """
    Run one chat completion through fast.claude_cli.
    Returns (content, tool_calls) — exactly one is non-None.
    Tool calling (what supermemory's memory agent actually uses — it sends
    `tools`, not response_format) is emulated: the tool schemas ride in the
    system prompt, claude answers with a JSON array of calls, and we translate
    that back into OpenAI `tool_calls`.
    """
    system_parts, convo = _flatten_convo(body.get("messages"))

    tools = body.get("tools") or []
    if tools:
        specs = [{"name": (t.get("function") or t).get("name"),
                  "description": (t.get("function") or t).get("description", ""),
                  "parameters": (t.get("function") or t).get("parameters", {})}
                 for t in tools]
        instr = (
            "You can call the tools listed below. To call tools, output EXACTLY ONE "
            "JSON array and nothing else — no prose before or after, no code fences, "
            "never two arrays. Each element must nest its fields under \"arguments\": "
            '[{"name": "<tool>", "arguments": {"<param>": <value>}}]. '
            "If no tool call is needed, respond with plain text.\n"
            "TOOLS:\n" + json.dumps(specs)
        )
        tc = body.get("tool_choice")
        if isinstance(tc, dict) and (tc.get("function") or {}).get("name"):
            instr += f"\nYou MUST call the tool named {tc['function']['name']}."
        elif tc == "required":
            instr += "\nYou MUST call at least one tool."
        system_parts.append(instr)

    # JSON mode: the CLI has no response_format switch, so instruct instead.
    rf = body.get("response_format") or {}
    json_mode = rf.get("type") in ("json_object", "json_schema")
    if json_mode:
        instr = "Respond with ONLY valid JSON — no prose, no markdown, no code fences."
        schema = (rf.get("json_schema") or {}).get("schema")
        if schema:
            instr += "\nThe JSON must conform to this JSON Schema:\n" + json.dumps(schema)
        system_parts.append(instr)

    system = "\n\n".join(p for p in system_parts if p) or "You are a helpful assistant."
    user = convo[-1]["content"] if convo else ""
    history = convo[:-1] or None
    # generous timeout: bridge clients (supermemory's memory agent) send long
    # multi-chunk prompts that overrun the voice path's default subprocess cap
    reply = fast.claude_cli(system, user, history=history, timeout=300)

    if tools:
        calls = _parse_tool_calls(reply)
        if calls:
            return None, calls
        print(f"[claw] /v1 bridge: tools offered but reply is prose: "
              f"{reply[:220]!r}", flush=True)
    return (_strip_fences(reply) if json_mode else reply), None


def _completion_json(model, content, tool_calls=None):
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": message,
            "finish_reason": "tool_calls" if tool_calls else "stop",
        }],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    """
    OpenAI-compatible /v1/chat/completions on top of the local `claude` CLI
    (Claude subscription — no API key). Non-agentic one-shot; usage is zeroed.
    stream=true is honored with a minimal SSE (single content chunk).
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": {"message": "invalid JSON body"}}, status_code=400)
    model = body.get("model") or "claude-local"
    msgs = body.get("messages") or []
    print(f"[claw] /v1 bridge req: model={model} stream={bool(body.get('stream'))} "
          f"msgs={len(msgs)} chars={sum(len(str(m.get('content') or '')) for m in msgs)} "
          f"rf={(body.get('response_format') or {}).get('type')} "
          f"tools={len(body.get('tools') or [])}", flush=True)
    try:
        # claude_cli is a blocking subprocess call — keep it off the event loop
        content, tool_calls = await run_in_threadpool(_bridge_completion, body)
    except Exception as e:
        # log it: bridge clients (memory agent) swallow errors silently, and a
        # quiet 500 here is how the supermemory index rotted unnoticed pre-B2
        print(f"[claw] /v1 bridge error: {type(e).__name__}: {str(e)[:300]}")
        return JSONResponse({"error": {"message": f"{type(e).__name__}: {e}"}},
                            status_code=500)

    if tool_calls:
        print(f"[claw] /v1 bridge -> {len(tool_calls)} tool call(s): "
              f"{[c['function']['name'] for c in tool_calls]}", flush=True)
        return _completion_json(model, None, tool_calls)

    if body.get("stream"):
        cid = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created = int(time.time())

        def _chunk(delta, finish=None):
            return "data: " + json.dumps({
                "id": cid, "object": "chat.completion.chunk", "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }) + "\n\n"

        def _sse():
            yield _chunk({"role": "assistant", "content": ""})
            yield _chunk({"content": content})
            yield _chunk({}, finish="stop")
            yield "data: [DONE]\n\n"

        return StreamingResponse(_sse(), media_type="text/event-stream")
    return _completion_json(model, content)


# ---- Skills Library (core/skills.py) ----

class SkillBody(BaseModel):
    """POST /skills — `body` is the markdown instruction text; it IS the skill."""
    name: str
    body: str
    category: str = "General"
    description: str = ""
    author: str = "You"
    triggers: list[str] = []
    bullets: list[str] = []
    activate: bool = False


class SkillPatch(BaseModel):
    """PUT /skills/{name} — every field optional; omitted ones keep their value."""
    name: str | None = None
    body: str | None = None
    category: str | None = None
    description: str | None = None
    author: str | None = None
    triggers: list[str] | None = None
    bullets: list[str] | None = None


class SkillRequest(BaseModel):
    """POST /skills/author — "a skill that checks my backtests for lookahead"."""
    request: str
    author: str = "You"
    activate: bool = True


def _card(s):
    """A skill minus its body — what the gallery needs (bodies are big)."""
    return {k: v for k, v in s.items() if k != "body"}


@app.get("/skills")
def get_skills():
    """
    The gallery: every skill in ~/.claw/skills/, its category/description/bullets,
    and whether it's active. `categories` is the filter list for the UI.
    Bodies are omitted (use GET /skills/{name} for one).
    """
    items = skills.list_skills()
    return {"skills": [_card(s) for s in items],
            "categories": skills.CATEGORIES,
            "active": [s["id"] for s in items if s["active"]]}


@app.get("/skills/{name}")
def get_skill(name: str):
    """One skill, body included."""
    s = skills.get(name)
    if s is None:
        return JSONResponse({"error": f"unknown skill: {name}"}, status_code=404)
    return s


@app.post("/skills")
def create_skill(body: SkillBody):
    """Create a skill — writes ~/.claw/skills/<slug>.md and returns the card."""
    try:
        s = skills.create_skill(
            name=body.name, body=body.body, category=body.category,
            description=body.description, author=body.author,
            triggers=body.triggers, bullets=body.bullets,
            activate_now=body.activate,
        )
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:                      # disk full, permissions, …
        return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=500)
    return _card(s)


@app.post("/skills/author")
def author_skill(body: SkillRequest):
    """
    Write a skill from a plain-language request — the "make a skill that…" flow,
    used by the Create form's "let Claw write it" button and by the voice lane.
    The local `claude` CLI drafts the front-matter + body; core/skills.py validates
    it and writes the file. Slow (a CLI turn), so the UI must show a spinner.
    """
    try:
        s = skills.create_from_request(body.request, author=body.author,
                                       activate_now=body.activate)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:
        return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=500)
    return s        # body included: the user should see what was written for them


@app.put("/skills/{name}")
def edit_skill(name: str, body: SkillPatch):
    """Edit a skill in place. The id/filename never changes, so it stays active."""
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        s = skills.update_skill(name, **fields)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:
        return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=500)
    if s is None:
        return JSONResponse({"error": f"unknown skill: {name}"}, status_code=404)
    return s


@app.delete("/skills/{name}")
def remove_skill(name: str):
    """Delete a skill's .md. always_on skills (the Claw persona) refuse."""
    try:
        s = skills.delete_skill(name)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:
        return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=500)
    if s is None:
        return JSONResponse({"error": f"unknown skill: {name}"}, status_code=404)
    return {"ok": True, "deleted": _card(s)}


@app.post("/skills/{name}/activate")
def activate_skill(name: str):
    """Switch a skill on — its body now rides into every reply and agent job."""
    s = skills.activate(name)
    if s is None:
        return JSONResponse({"error": f"unknown skill: {name}"}, status_code=404)
    return _card(s)


@app.post("/skills/{name}/deactivate")
def deactivate_skill(name: str):
    """Switch a skill off. always_on skills (the Claw persona) stay on."""
    s = skills.deactivate(name)
    if s is None:
        return JSONResponse({"error": f"unknown skill: {name}"}, status_code=404)
    return _card(s)


@app.get("/jobs")
def list_jobs():
    """All background agent jobs, newest first."""
    return {"jobs": jobs.list_jobs()}


@app.get("/jobs/{job_id}")
def get_job(job_id: str):
    """One background agent job (status/result), 404 when unknown."""
    j = jobs.get(job_id)
    if j is None:
        return JSONResponse({"error": f"unknown job: {job_id}"}, status_code=404)
    return j


@app.post("/brain/reset")
def brain_reset():
    """Forget the current agentic conversation; the next turn starts cold.

    Exists for ClawBench: with one warm session, scenario N sees scenario N-1's
    history, so "Cancel it." silently resolved against the PREVIOUS scenario and the
    whole suite quietly measured a conversation instead of 25 independent turns.
    No-op in router mode, which holds no session to drop.
    """
    try:
        from . import agent_brain
        agent_brain.reset()
        return {"ok": True, "reset": True}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


class SimBody(BaseModel):
    scene: dict | None = None


@app.post("/brain/sim")
def brain_sim_load(body: SimBody):
    """Load (or, with no scene, clear) the simulated screen the brain's screen tools
    act on. ClawBench only: refused unless this core runs with `dry_act: true`, so a
    real Claw can never be pointed at a fake screen."""
    from . import simscreen
    if not config.get("dry_act", False):
        return {"ok": False, "error": "the simulated screen needs dry_act: true"}
    if body.scene is None:
        simscreen.clear()
        return {"ok": True, "active": False}
    problems = simscreen.load(body.scene)
    if problems:
        simscreen.clear()
        return {"ok": False, "error": "; ".join(problems)}
    return {"ok": True, "active": True}


@app.get("/brain/sim")
def brain_sim_state():
    """The simulated screen's end state: current screen, field values, events."""
    from . import simscreen
    return {"ok": True, **simscreen.state()}


@app.get("/brain/trace")
def brain_trace():
    """The tool calls the most recent AGENTIC turn made, in order — the signal bench/
    grades process on (did it `see` before it clicked? how many steps? what errored?).

    `calls` is empty in router mode, and that is the honest answer rather than an
    error: the regex router genuinely makes no agentic tool calls. Read it straight
    after the /ask it belongs to — turns are serialized, so there is no interleaving,
    but there is also no history beyond the last one.
    """
    try:
        from . import agent_brain
        return {"ok": True, **agent_brain.last_trace()}
    except Exception as e:      # never let instrumentation 500 a benchmark run
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "calls": []}


@app.on_event("startup")
def _startup():
    # first run: seed the bundled first-party skills into ~/.claw/skills/ so the
    # gallery is never empty (same pattern as the config template in core/config.py)
    try:
        skills.seed_defaults()
        print(f"[claw] skills: {len(skills.active_skills())} active "
              f"of {len(skills.list_skills())}")
    except Exception as e:
        print(f"[claw] skills unavailable (continuing without): {e}")
    # warm the STT model so the first voice request isn't slow
    try:
        stt.warm()
    except Exception as e:  # don't block server boot on model download
        print(f"[claw] STT warm failed (will lazy-load): {e}")
    # if the agentic brain is on, connect its warm session at boot so the first turn
    # isn't the ~9s cold-start
    try:
        from . import config as _cfg
        if str(_cfg.get("brain_mode", "router")) == "agentic":
            from . import agent_brain
            agent_brain.warmup()
    except Exception as e:
        print(f"[claw] agentic warmup skipped: {e}")
    # same for the neural voice (kokoro): load the model + compile the MLX graph
    # now, so the first sentence of the first reply doesn't pay for it
    try:
        tts.warm()
    except Exception as e:
        print(f"[claw] TTS warm failed (will lazy-load): {e}")
    # mirror OpenClaw's memory into the vault so recall sees one unified graph
    try:
        from . import sync
        n = sync.sync_openclaw_memory()
        print(f"[claw] synced {n} OpenClaw memory files into the vault")
    except Exception as e:
        print(f"[claw] memory sync skipped: {e}")
    # periodic re-sync: refresh the OpenClaw mirror and index new/changed vault
    # notes into the memory backend (supermemory) every 30 minutes.
    threading.Thread(target=_resync_loop, daemon=True).start()


_RESYNC_INTERVAL = 30 * 60  # seconds
_RESYNC_FIRST_DELAY = 60    # let the server settle (STT warm etc.) before pass 1


def _resync_loop():
    time.sleep(_RESYNC_FIRST_DELAY)
    while True:
        try:
            from . import backfill_memory, sync
            n = sync.sync_openclaw_memory()
            m = backfill_memory.index_changed_notes()
            print(f"[claw] re-sync: {n} OpenClaw files mirrored, "
                  f"{m} vault notes (re)indexed")
        except Exception as e:
            print(f"[claw] re-sync warning: {e}")
        time.sleep(_RESYNC_INTERVAL)


def main():
    """Entry point (python -m core.server / the packaged claw-core binary).

    Port resolution: --port flag > CLAW_PORT env > config `port` > 8848.
    The overrides exist so a packaged/test instance can boot on a spare port
    without touching the user's config (packaging Phase A3)."""
    import argparse
    import uvicorn
    parser = argparse.ArgumentParser(prog="claw-core", description="Claw Core server")
    parser.add_argument("--port", type=int, default=None,
                        help="listen port (overrides CLAW_PORT and config)")
    parser.add_argument("--host", default=None,
                        help="bind host (default: config, 127.0.0.1)")
    args = parser.parse_args()
    c = config.load()
    port = args.port or int(os.environ.get("CLAW_PORT") or c.get("port", 8848))
    host = args.host or c.get("host", "127.0.0.1")
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
