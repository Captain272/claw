"""
Companion mode — start once, then it's a conversation.

Open a session and the mic stays live. Energy-based voice-activity detection
segments your turns; when you stop talking it transcribes, answers (with the
conversation so far in context), speaks back, and keeps listening — hands-free,
no key between turns. Half-duplex: it stops listening while it talks so it never
hears its own voice. Ends when you say a stop phrase ("that's all", "goodbye") or
after a stretch of silence.

This is the soul of Claw-as-companion. Reliability bits worth knowing:
  * energy VAD with an auto-calibrated noise floor (no model dep)
  * half-duplex turn-taking (mic torn down during TTS) → no echo, no barge-in yet
"""
import collections
import re
import subprocess
import tempfile
import time
import wave

import numpy as np

from . import config, router, stt, tts

# Audio format (matches parakeet's expected input)
RATE = 16000
FRAME_MS = 30
FRAME_BYTES = int(RATE * FRAME_MS / 1000) * 2  # 16-bit mono

# Turn-taking tuning
SILENCE_HANGOVER_MS = 800     # silence after speech that ends a turn
MIN_SPEECH_MS = 300           # ignore blips shorter than this
MAX_TURN_S = 30               # hard cap on one utterance
START_SPEECH_FRAMES = 3       # consecutive speech frames to commit to "speaking"
IDLE_TIMEOUT_S = 300          # end the session after this much total silence
ENERGY_MARGIN = 2.2           # speech threshold = noise_floor * margin

_STOP_PHRASES = re.compile(
    r"\b(that's all|thats all|stop listening|goodbye|good bye|bye claw|"
    r"that is all|we're done|were done|we are done|exit|end session)\b",
    re.IGNORECASE,
)


def _mic_index():
    return str(config.load().get("mic_index", "0"))


def _rms(frame_bytes):
    if not frame_bytes:
        return 0.0
    a = np.frombuffer(frame_bytes, dtype=np.int16).astype(np.float32)
    if a.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(a * a)))


def _open_mic():
    """Start ffmpeg streaming raw s16le mono PCM to stdout."""
    return subprocess.Popen(
        ["ffmpeg", "-f", "avfoundation", "-i", f":{_mic_index()}",
         "-ar", str(RATE), "-ac", "1", "-f", "s16le", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )


def _read_frame(proc):
    return proc.stdout.read(FRAME_BYTES)


def _calibrate(proc, ms=500):
    """Sample ambient noise to set the speech threshold."""
    frames = max(1, ms // FRAME_MS)
    vals = []
    for _ in range(frames):
        f = _read_frame(proc)
        if len(f) == FRAME_BYTES:
            vals.append(_rms(f))
    floor = float(np.median(vals)) if vals else 50.0
    return max(floor * ENERGY_MARGIN, 120.0)  # absolute floor so dead-silent rooms still gate


def _record_turn(proc, threshold):
    """
    Block until one utterance completes. Returns raw PCM bytes, or b"" on idle timeout.
    """
    speech = []
    pre = collections.deque(maxlen=START_SPEECH_FRAMES)  # roll-in before commit
    speaking = False
    speech_frames = 0
    silence_ms = 0
    idle_ms = 0
    hangover = SILENCE_HANGOVER_MS

    while True:
        f = _read_frame(proc)
        if len(f) != FRAME_BYTES:
            break
        loud = _rms(f) > threshold

        if not speaking:
            idle_ms += FRAME_MS
            pre.append(f)
            if loud:
                speech_frames += 1
                if speech_frames >= START_SPEECH_FRAMES:
                    speaking = True
                    speech.extend(pre)      # include the roll-in frames
                    silence_ms = 0
            else:
                speech_frames = 0
            if idle_ms >= IDLE_TIMEOUT_S * 1000:
                return b""                   # nobody's talking → end session
        else:
            speech.append(f)
            silence_ms = 0 if loud else silence_ms + FRAME_MS
            if silence_ms >= hangover:
                break                        # end of turn
            if len(speech) * FRAME_MS >= MAX_TURN_S * 1000:
                break                        # safety cap

    if len(speech) * FRAME_MS < MIN_SPEECH_MS:
        return b"\x00"  # too short → sentinel "heard nothing useful, keep listening"
    return b"".join(speech)


def _pcm_to_wav(pcm):
    path = tempfile.mktemp(suffix=".wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return path


def run():
    """Run the companion conversation loop until a stop phrase or idle timeout."""
    print("[companion] warming up …", flush=True)
    stt.warm()
    tts.speak("I'm listening.", blocking=True)
    history = []

    while True:
        proc = _open_mic()
        try:
            threshold = _calibrate(proc)
            print(f"[companion] listening (threshold={threshold:.0f}) …", flush=True)
            pcm = _record_turn(proc, threshold)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()

        if pcm == b"":
            tts.speak("I'll be here when you need me.", blocking=True)
            print("[companion] idle timeout — session ended.", flush=True)
            return
        if pcm == b"\x00":
            continue  # blip / noise, keep listening

        wav = _pcm_to_wav(pcm)
        text = stt.transcribe(wav)
        if not text:
            continue
        print(f"🎙  {text}", flush=True)

        if _STOP_PHRASES.search(text):
            tts.speak("Okay, talk soon.", blocking=True)
            print("[companion] stop phrase — session ended.", flush=True)
            return

        result = router.answer(text, history=history)
        reply = result.get("speak") or result.get("answer") or ""
        print(f"[{result.get('route')}] {reply}", flush=True)
        if result.get("note_path"):
            print(f"📝 {result['note_path']}", flush=True)

        # half-duplex: speak with the mic torn down so we don't transcribe ourselves
        tts.speak(reply, blocking=True)

        history.append({"role": "user", "content": text})
        history.append({"role": "assistant", "content": result.get("answer") or reply})
        history[:] = history[-12:]  # keep the last few turns


if __name__ == "__main__":
    run()
