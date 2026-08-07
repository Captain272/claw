"""
Audio-route sanity — catch the Bluetooth 'hands-free' trap.

Classic Bluetooth can't carry high-quality output AND a microphone at once. The moment
any app opens the mic, macOS flips the headset to the Hands-Free Profile: 16 kHz mono,
telephone quality — so music, video, calls all sound muffled. If the DEFAULT input and
DEFAULT output are the SAME Bluetooth device, every voice session (Claw, WhatsApp, Meet)
degrades everything you hear.

We can't fix macOS's Bluetooth stack, but we can DETECT the trap and tell the user the one
change that fixes it: pick a non-Bluetooth mic for input, keep the headset for output.
"""
import functools
import json
import subprocess

from .log import get_logger

log = get_logger(__name__)


def _profiler():
    r = subprocess.run(["system_profiler", "SPAudioDataType", "-json"],
                       capture_output=True, text=True, timeout=8)
    return json.loads(r.stdout or "{}")


def default_devices():
    """CoreAudio's current default input/output as
    {'input': {'name', 'bluetooth', 'transport'}, 'output': {...}}. Empty dicts if
    unknown. Best-effort — never raises."""
    out = {"input": {}, "output": {}}
    try:
        items = _profiler().get("SPAudioDataType", [{}])[0].get("_items", [])
    except Exception as e:
        log.warning("audio: system_profiler read failed: %s", e)
        return out
    for it in items:
        transport = str(it.get("coreaudio_device_transport", "")).replace(
            "coreaudio_device_type_", "")
        info = {"name": it.get("_name", "?"), "transport": transport,
                "bluetooth": transport == "bluetooth"}
        if it.get("coreaudio_default_audio_input_device") == "spaudio_yes":
            out["input"] = info
        if it.get("coreaudio_default_audio_output_device") == "spaudio_yes":
            out["output"] = info
    return out


def mic_conflict(devs=None):
    """A one-line warning if the audio route will degrade quality (the same Bluetooth
    device is both mic and speaker), else None."""
    d = devs or default_devices()
    inp, outp = d.get("input", {}), d.get("output", {})
    if inp.get("bluetooth") and inp.get("name") and inp.get("name") == outp.get("name"):
        name = inp["name"]
        return (f"Your mic and speakers are the same Bluetooth device ({name}). "
                "Classic Bluetooth drops to telephone quality whenever the mic is on, so "
                "audio will sound muffled during voice. Fix: System Settings > Sound > "
                "Input > pick a non-Bluetooth mic, and keep the headset as Output.")
    return None


@functools.lru_cache(maxsize=1)
def warn_once():
    """Log the conflict warning at most once per process; returns the message (or '')."""
    msg = mic_conflict()
    if msg:
        log.warning("audio: %s", msg)
    return msg or ""
