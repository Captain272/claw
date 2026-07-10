"""
Text-to-speech via macOS native voices (`say`) — instant, free, "belongs to the PC".

Speaks asynchronously so the server can return immediately. The last async `say`
process is tracked so callers can barge-in (stop()) when the user starts talking.
Swap to kokoro-mlx later for higher-quality local voice without touching callers.
"""
import re
import subprocess

from . import config

_PROC = None  # last non-blocking `say` process (for barge-in)

# Safety net (B1): models occasionally leak emoji (the OpenClaw persona seeds a
# lobster), markdown remnants, or a "SUMMARY:" label into `speak` text — `say`
# reads them aloud. Strip them all right before speech.
_EMOJI_RE = re.compile(
    "["
    "\\U0001F000-\\U0001FAFF"   # mahjong/dominoes .. symbols & pictographs (the lobster)
    "\\U0001F1E6-\\U0001F1FF"   # regional indicators (flags)
    "\\u2600-\\u27BF"           # misc symbols + dingbats (sun, check, sparkles)
    "\\u2B00-\\u2BFF"           # arrows/stars (star emoji)
    "\\uFE0E\\uFE0F"            # variation selectors
    "\\u200D"                  # zero-width joiner
    "]+"
)
_MARKDOWN_RE = re.compile(r"[*#`]+")            # bold/italics, headers, code ticks
_SUMMARY_LABEL_RE = re.compile(r"^\s*SUMMARY:\s*", re.IGNORECASE)


def clean_for_speech(text):
    """Return `text` safe for TTS: no emoji, no markdown remnants, no leading
    'SUMMARY:' label. Collapses the whitespace the removals leave behind."""
    if not text:
        return text
    text = _SUMMARY_LABEL_RE.sub("", text)
    text = _EMOJI_RE.sub("", text)
    text = _MARKDOWN_RE.sub("", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def speak(text, blocking=False):
    """Speak `text` aloud using the configured macOS voice."""
    global _PROC
    text = clean_for_speech(text)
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
