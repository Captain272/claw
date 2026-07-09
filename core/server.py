"""
Claw Core HTTP server (loopback only).

The voice front-end talks to this:
  GET  /health            -> liveness
  POST /ask    {text}     -> text in, answer out (+ optional spoken reply)
  POST /listen <audio>    -> audio in -> STT -> answer -> spoken reply
  GET  /jobs, /jobs/{id}  -> background agent job registry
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

from . import config, fast, jobs, router, stt, tts

app = FastAPI(title="Claw Core")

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


@app.get("/health")
def health():
    return {"ok": True, "service": "claw-core"}


@app.post("/ask")
def ask(body: AskBody):
    try:
        result = router.answer(body.text, save=body.save)
    except Exception as e:
        return {"query": body.text, "route": None, "answer": "", "speak": "",
                "note_path": None, "error": str(e)}
    if body.speak and result.get("speak"):
        tts.speak(result["speak"])
    return {"query": body.text, **result}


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
    # The client does its own TTS on this path, so core never speaks here.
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
            result = router.answer(transcript, save=save, image_path=image_path,
                                   history=_parse_history(history))
        except Exception as e:
            return {"transcript": transcript, "answer": "", "speak": "",
                    "note_path": None, "route": None, "error": str(e)}
        # speak=false when the renderer does its own TTS (in-window companion)
        if speak and result.get("speak"):
            tts.speak(result["speak"])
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


def _bridge_completion(body):
    """Run one chat completion through fast.claude_cli. Returns the answer text."""
    system_parts, convo = [], []
    for m in body.get("messages") or []:
        text = _content_text(m.get("content"))
        if m.get("role") == "system":
            system_parts.append(text)
        else:
            convo.append({"role": m.get("role", "user"), "content": text})
    # JSON mode: clients (e.g. supermemory's memory agent) may demand structured
    # output — the CLI has no response_format switch, so instruct instead.
    rf = body.get("response_format") or {}
    if rf.get("type") in ("json_object", "json_schema"):
        instr = ("Respond with ONLY valid JSON — no prose, no markdown, no code fences.")
        schema = (rf.get("json_schema") or {}).get("schema")
        if schema:
            instr += "\nThe JSON must conform to this JSON Schema:\n" + json.dumps(schema)
        system_parts.append(instr)
    system = "\n\n".join(p for p in system_parts if p) or "You are a helpful assistant."
    user = convo[-1]["content"] if convo else ""
    history = convo[:-1] or None
    return fast.claude_cli(system, user, history=history)


def _completion_json(model, content):
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": content},
            "finish_reason": "stop",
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
    try:
        # claude_cli is a blocking subprocess call — keep it off the event loop
        content = await run_in_threadpool(_bridge_completion, body)
    except Exception as e:
        return JSONResponse({"error": {"message": f"{type(e).__name__}: {e}"}},
                            status_code=500)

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


@app.on_event("startup")
def _startup():
    # warm the STT model so the first voice request isn't slow
    try:
        stt.warm()
    except Exception as e:  # don't block server boot on model download
        print(f"[claw] STT warm failed (will lazy-load): {e}")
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
    import uvicorn
    c = config.load()
    uvicorn.run(app, host=c.get("host", "127.0.0.1"), port=c.get("port", 8848))


if __name__ == "__main__":
    main()
