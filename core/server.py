"""
Claw Core HTTP server (loopback only).

The voice front-end talks to this:
  GET  /health            -> liveness
  POST /ask    {text}     -> text in, answer out (+ optional spoken reply)
  POST /listen <audio>    -> audio in -> STT -> answer -> spoken reply

Everything is grounded in personal context and persists research to Obsidian.
"""
import json
import os
import tempfile
import pathlib

from fastapi import FastAPI, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from . import config, router, stt, tts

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


def main():
    import uvicorn
    c = config.load()
    uvicorn.run(app, host=c.get("host", "127.0.0.1"), port=c.get("port", 8848))


if __name__ == "__main__":
    main()
