"""
Local speech-to-text via parakeet-mlx (NVIDIA Parakeet on Apple MLX).

Runs on the M4's GPU/ANE — accurate, fast, free, no audio leaves the machine.
Model is loaded once and kept warm.
"""
import functools
import os

# HF's Xet download backend stalls on this machine; force standard HTTPS downloads.
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

from . import config


@functools.lru_cache(maxsize=1)
def _model():
    from parakeet_mlx import from_pretrained
    name = config.load().get("stt", {}).get(
        "model", "mlx-community/parakeet-tdt-0.6b-v2"
    )
    return from_pretrained(name)


def _to_wav(audio_path):
    """
    Normalize any input (webm/opus/mp3/m4a/...) to 16 kHz mono wav via ffmpeg,
    so the front-end can send whatever the browser recorded. Returns a temp path,
    or the original if it's already a wav.
    """
    import subprocess, tempfile, pathlib
    p = pathlib.Path(audio_path)
    if p.suffix.lower() == ".wav":
        return str(p), False
    out = tempfile.NamedTemporaryFile(suffix=".wav", delete=False).name
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(p), "-ar", "16000", "-ac", "1", out],
        capture_output=True, check=True,
    )
    return out, True


def transcribe(audio_path):
    """Transcribe an audio file path (any common format) -> text."""
    wav, is_temp = _to_wav(audio_path)
    try:
        result = _model().transcribe(str(wav))
    finally:
        if is_temp:
            import os as _os
            try: _os.unlink(wav)
            except OSError: pass
    # parakeet-mlx returns an object with `.text`
    text = getattr(result, "text", None)
    if text is None and isinstance(result, str):
        text = result
    return (text or "").strip()


def warm():
    """Pre-load the model (call at server startup to avoid first-request latency)."""
    _model()
