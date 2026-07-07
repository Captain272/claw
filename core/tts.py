"""
Text-to-speech via macOS native voices (`say`) — instant, free, "belongs to the PC".

Speaks asynchronously so the server can return immediately. Swap to kokoro-mlx later
for higher-quality local voice without touching callers.
"""
import subprocess

from . import config


def speak(text, blocking=False):
    """Speak `text` aloud using the configured macOS voice."""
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
        subprocess.Popen(cmd)
