"""
Text-to-speech via macOS native voices (`say`) — instant, free, "belongs to the PC".

Speaks asynchronously so the server can return immediately. The last async `say`
process is tracked so callers can barge-in (stop()) when the user starts talking.
Swap to kokoro-mlx later for higher-quality local voice without touching callers.
"""
import subprocess

from . import config

_PROC = None  # last non-blocking `say` process (for barge-in)


def speak(text, blocking=False):
    """Speak `text` aloud using the configured macOS voice."""
    global _PROC
    if not text:
        return
    cfg = config.load().get("tts", {})
    cmd = ["say"]
    voice = cfg.get("voice")
    if voice:
        cmd += ["-v", voice]
    rate = cfg.get("rate")
    if rate:
        cmd += ["-r", str(rate)]
    cmd.append(text)
    if blocking:
        subprocess.run(cmd)
    else:
        stop()  # never overlap two voices
        _PROC = subprocess.Popen(cmd)


def stop():
    """Kill in-flight speech (barge-in: the user started talking over us)."""
    global _PROC
    p, _PROC = _PROC, None
    if p is not None and p.poll() is None:
        try:
            p.terminate()
        except Exception:
            pass


def is_speaking():
    """True while a non-blocking `say` is still talking."""
    return _PROC is not None and _PROC.poll() is None
