"""
Companion mode — start once, then it's a conversation.

Open a session and the mic stays live. Energy-based voice-activity detection
segments your turns; when you stop talking it transcribes, answers (with the
conversation so far in context), speaks back, and keeps listening — hands-free,
no key between turns. Ends when you say a stop phrase ("that's all", "goodbye")
or after a stretch of silence.

Wake mode (`python -m core.companion --wake`, ./scripts/wake.sh): always-on.
Every utterance is transcribed LOCALLY (parakeet), and only ones that start with
a wake phrase ("hey claw …") are processed — everything else is dropped silently.
That local-STT prefix gate is the privacy boundary: nothing leaves the machine
unless you addressed Claw. "claw agent …" forces the request onto the agent lane.

Reliability bits worth knowing:
  * energy VAD with an auto-calibrated noise floor (no model dep)
  * barge-in: replies are spoken async; if you start talking over Claw, the
    speech is killed (tts.stop()) and your utterance wins. While Claw is talking
    the VAD threshold is raised so its own voice doesn't trip the gate.
"""
import collections
import functools
import random
import re
import subprocess
import sys
import tempfile
import wave

import numpy as np

from . import audio, config, router, session_log, stt, tts, vad

# Audio format (matches parakeet's expected input)
RATE = 16000
FRAME_MS = 30
FRAME_BYTES = int(RATE * FRAME_MS / 1000) * 2  # 16-bit mono

# Turn-taking tuning
SILENCE_HANGOVER_MS = 1400    # silence after speech that ends a turn — 800ms cut
                              # people off mid-thought; a natural pause is ~1s
MIN_SPEECH_MS = 300           # ignore blips shorter than this
MAX_TURN_S = 30               # hard cap on one utterance
START_SPEECH_FRAMES = 3       # consecutive speech frames to commit to "speaking"
IDLE_TIMEOUT_S = 300          # end the session after this much total silence
ENERGY_MARGIN = 2.2           # speech threshold = noise_floor * margin
BARGE_MULT = 1.8              # while Claw speaks, require this much more energy
                              # to trip the VAD (so Claw doesn't barge itself in)

_STOP_PHRASES = re.compile(
    r"\b(that's all|thats all|stop listening|goodbye|good bye|bye claw|"
    r"that is all|we're done|were done|we are done|exit|end session)\b",
    re.IGNORECASE,
)


# ---- wake word ----

@functools.lru_cache(maxsize=32)
def _wake_re(phrase):
    """
    Tolerant matcher for a wake phrase at the start of a transcript:
    case-insensitive, survives punctuation/commas between and after the words
    ("Hey, Claw — what's up?").
    """
    words = [re.escape(w) for w in phrase.split()]
    return re.compile(
        r"^\W*" + r"[\s,.!?;:—-]+".join(words) + r"\b[\s,.!?;:—-]*",
        re.IGNORECASE,
    )


def strip_wake(text, wake_words=None, agent_wake_words=None):
    """
    Wake gate. If `text` starts with a wake phrase, return (rest, force_agent)
    with the phrase stripped; otherwise None (caller drops the utterance).
    Agent wake phrases are checked FIRST — they're a superset of the plain ones
    ("hey claw agent …" must not match as "hey claw" + "agent …").
    """
    c = config.load()
    if wake_words is None:
        wake_words = c.get("wake_words", ["hey claw", "claw"])
    if agent_wake_words is None:
        agent_wake_words = c.get("agent_wake_words", ["hey claw agent", "claw agent"])
    candidates = [(p, True) for p in agent_wake_words] + [(p, False) for p in wake_words]
    for phrase, force_agent in candidates:
        m = _wake_re(phrase).match(text or "")
        if m:
            return text[m.end():].strip(), force_agent
    return None


# ---- mic / VAD ----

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


def _record_turn(proc, threshold, gate=None):
    """
    Block until one utterance completes. Returns raw PCM bytes, or b"" on idle timeout.
    Barge-in: if the user starts talking while Claw is speaking, the speech is killed.
    `gate` is a vad.SpeechGate — a real speech model that rejects music/noise/Claw's own
    voice that raw energy would mistake for speech; falls back to energy when absent.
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
        # while Claw is talking, demand more energy so its own voice can't trip the gate
        thresh = threshold * (BARGE_MULT if tts.is_speaking() else 1.0)
        energy = _rms(f)
        # energy clears the floor AND (if we have a VAD) it's actually voiced speech
        loud = gate.is_speech(f, energy, thresh) if gate else (energy > thresh)

        if not speaking:
            idle_ms += FRAME_MS
            pre.append(f)
            if loud:
                speech_frames += 1
                if speech_frames >= START_SPEECH_FRAMES:
                    speaking = True
                    tts.stop()              # barge-in: the user wins over Claw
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


def run(wake=False):
    """
    Run the companion conversation loop until a stop phrase or idle timeout.
    wake=True -> always-on: only utterances starting with a wake word are
    processed (agent wake words force the agent lane); no idle timeout.
    """
    print(f"[companion] warming up{' (wake mode)' if wake else ''} …", flush=True)
    stt.warm()
    try:
        tts.warm()   # load the neural voice now, not on the first reply
    except Exception as e:
        print(f"[companion] TTS warm failed (will lazy-load): {e}", flush=True)
    cfg = config.load()
    if wake:
        words = cfg.get("wake_words", ["hey claw"])
        tts.speak(f"I'm here — just say {words[0]}.", blocking=True)
    else:
        greet = cfg.get("greeting")   # let the user set their own opener
        if not greet:
            greet = random.choice([
                "Hey! What are we doing?",
                "Hey — what do you need?",
                "Right here. What's up?",
                "Yep, I'm all ears.",
                "Hey, what can I get done for you?",
            ])
        tts.speak(greet, blocking=True)
    history = []
    threshold = None
    cfg = config.load()
    gate = vad.SpeechGate(RATE, aggressiveness=int(cfg.get("vad_aggressiveness", 2)))
    # Warn if the mic and speakers are the same Bluetooth device — that route degrades ALL
    # audio to telephone quality the moment we open the mic (not a Claw bug, a BT limit).
    try:
        conflict = audio.warn_once()
        if conflict:
            print(f"[companion] ⚠ audio: {conflict}", flush=True)
    except Exception:
        pass

    while True:
        proc = _open_mic()
        try:
            if threshold is None:
                # calibrate once, while nothing is being spoken — recalibrating
                # every turn would sample Claw's own (async) voice
                threshold = _calibrate(proc)
                print(f"[companion] listening (threshold={threshold:.0f}, "
                      f"vad={'neural' if gate.neural else 'energy'}) …", flush=True)
            pcm = _record_turn(proc, threshold, gate)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()

        if pcm == b"":
            if wake:
                continue  # always-on: never end on idle
            tts.speak("I'll be here when you need me.", blocking=True)
            print("[companion] idle timeout — session ended.", flush=True)
            return
        if pcm == b"\x00":
            continue  # blip / noise, keep listening

        wav = _pcm_to_wav(pcm)
        text = stt.transcribe(wav)
        if not text:
            continue

        force_lane = None
        if wake:
            # NB: don't name this `gate` — that's the SpeechGate passed to _record_turn
            # above; reassigning it here clobbered the VAD and crashed turn 2 of wake mode.
            wk = strip_wake(text)
            if wk is None:
                continue  # not addressed to Claw → drop silently (privacy gate)
            text, force_agent = wk
            force_lane = "agent" if force_agent else None
            if not text:
                tts.speak("Yes?")
                continue
        print(f"🎙  {text}", flush=True)

        if _STOP_PHRASES.search(text):
            tts.speak("Okay, talk soon.", blocking=True)
            print("[companion] stop phrase — session ended.", flush=True)
            return

        # Speak WHILE the model generates: each finished sentence goes straight to
        # the speech queue, so Claw answers as it thinks instead of sitting silent
        # and then reciting the whole reply. Lanes that can't stream arrive whole
        # and are spoken once (below), exactly as before.
        tts.stop()   # new turn supersedes anything still being said
        speaker = tts.SentenceSpeaker()
        result = {}
        for kind, payload in router.answer_stream(text, history=history, lane=force_lane):
            if kind == "delta":
                speaker.feed(payload)
            else:
                result = payload
        speaker.flush()

        reply = result.get("speak") or result.get("answer") or ""
        print(f"[{result.get('route')}] {reply}", flush=True)
        if result.get("note_path"):
            print(f"📝 {result['note_path']}", flush=True)
        if result.get("job_id"):
            print(f"🤖 agent job {result['job_id']} running in background", flush=True)

        # queued speech is async: the next _record_turn starts immediately, so the
        # user can talk over the reply and barge-in (tts.stop()) will cut it off
        if not speaker.spoke and reply:
            tts.speak(reply)

        history.append({"role": "user", "content": text})
        history.append({"role": "assistant", "content": result.get("answer") or reply})
        history[:] = history[-12:]  # keep the last few turns
        # Persist a one-line trail so Claw remembers what we did ACROSS launches (the warm
        # session only spans one run). The brain injects the recent trail at startup.
        try:
            session_log.log_turn(text, reply)
        except Exception:
            pass


if __name__ == "__main__":
    run(wake="--wake" in sys.argv)
