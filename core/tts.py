"""
Text-to-speech — a real neural voice (kokoro-mlx), local and keyless.

Engines (config `tts.engine` — this key IS read, it's a real switch now):
  kokoro     -> kokoro-mlx (Kokoro-82M on Apple MLX). Natural-sounding, runs on
                the M-series GPU, no key, nothing leaves the machine after the
                first model pull. THE DEFAULT.
  macos_say  -> the built-in `say` command. Also the automatic FALLBACK whenever
                kokoro can't load or synth raises: a voice turn must never crash
                (repo rule: fail soft). Sounds like the old formant synth unless
                a premium Apple voice is installed.

Both engines produce float32 samples at 24kHz, which go out through ONE shared
audio stream — so barge-in and speaking-state behave identically whichever
engine spoke.

Speech is a two-stage pipeline, which is what lets Claw talk WHILE the model is
still writing:

    speak(text, queue=True) -> _TEXT_Q -> synth thread -> _AUDIO_Q -> play thread

The streaming lanes hand us each sentence the moment it lands. The synth thread
runs AHEAD of the play thread (synth is ~0.1-0.5s/sentence, playback is several
seconds), so sentence N+1 is already rendered by the time sentence N stops
playing: speech starts on the FIRST sentence and then runs continuously — no
gaps, no overlap, and never a wait for the whole answer.

The audio device is opened ONCE and held. Spawning `afplay` (or opening a fresh
stream) per sentence costs ~1s of device setup each time, which is precisely
what makes streamed speech sound choppy — that gap is the bug, not a detail.

Barge-in is load-bearing (companion.py calls stop() the moment the user talks):
stop() bumps a generation counter, drains both queues and aborts the stream, so
work already in flight on the worker threads is discarded instead of being
spoken, and audio already buffered in the device is dropped.
"""
import os
import re
import subprocess
import tempfile
import threading
from queue import Empty, Queue

import numpy as np

# HF's Xet backend stalls on this machine (same as core/stt.py), and the model
# fetch progress bars would spam the server log on every boot.
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

from . import config

# Safety net (B1): models occasionally leak emoji (the OpenClaw persona seeds a
# lobster), markdown remnants, or a "SUMMARY:" label into `speak` text — TTS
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


# ---- speech pipeline state (module-level: one mouth per process) ----

SAMPLE_RATE = 24000          # kokoro's native rate; `say` is rendered to match
_BLOCK = SAMPLE_RATE // 10   # write 100ms at a time -> stop() lands within ~100ms

_LOCK = threading.RLock()
_GEN = 0            # bumped by stop() — invalidates queued + in-flight speech
_PENDING = 0        # utterances queued or in flight (synth + playback)
_PLAYING = False    # samples are being written to the device right now
_STREAM = None      # the one persistent sounddevice OutputStream
_STREAM_DEV = None  # the device index _STREAM was opened on (see _output_stream)
_TEXT_Q = Queue()   # (gen, text)    -> synth thread
_AUDIO_Q = Queue()  # (gen, samples) -> play thread
_WORKERS = False
_KOKORO = None
_KOKORO_DEAD = False   # kokoro failed once -> degrade to `say` for this process


def _cfg():
    return config.load().get("tts", {}) or {}


def _engine():
    return str(_cfg().get("engine") or "kokoro").lower()


# ---- engines: text -> temp wav ----

def _kokoro_model():
    """Load Kokoro-82M once and keep it warm (module-level cache)."""
    global _KOKORO
    if _KOKORO is None:
        from kokoro_mlx import KokoroTTS
        _KOKORO = KokoroTTS.from_pretrained()
    return _KOKORO


def _synth_kokoro(text, cfg):
    """-> float32 samples @ SAMPLE_RATE. Raises if the voice/model is bad (the
    caller degrades to `say`)."""
    result = _kokoro_model().generate(
        text,
        voice=str(cfg.get("kokoro_voice") or "af_heart"),
        speed=float(cfg.get("kokoro_speed") or 1.0),
        sample_rate=SAMPLE_RATE,
    )
    return np.asarray(result.audio, dtype=np.float32).flatten()


def _synth_say(text, cfg):
    """macOS `say` rendered to samples (not played directly), so playback,
    barge-in and is_speaking() stay one code path for both engines."""
    import soundfile as sf
    path = tempfile.mktemp(suffix=".wav")
    cmd = ["say", "-o", path, f"--data-format=LEI16@{SAMPLE_RATE}"]
    voice = cfg.get("voice")
    if voice:
        cmd += ["-v", str(voice)]
    rate = cfg.get("rate")
    if rate:
        cmd += ["-r", str(rate)]
    cmd.append(text)
    try:
        subprocess.run(cmd, check=True, capture_output=True)
        audio, _ = sf.read(path, dtype="float32")
    finally:
        _unlink(path)
    return np.asarray(audio, dtype=np.float32).flatten()


def _degrade(err):
    """Log once, then fall back to `say` for the rest of the process — retrying a
    broken model on every sentence would stall every voice turn."""
    global _KOKORO_DEAD
    with _LOCK:
        first, _KOKORO_DEAD = not _KOKORO_DEAD, True
    if first:
        print(f"[claw] TTS: kokoro unavailable ({err}) — falling back to macOS `say`",
              flush=True)


def _synth(text):
    """text -> float32 samples, or None if even `say` failed. Never raises."""
    cfg = _cfg()
    if _engine() == "kokoro" and not _KOKORO_DEAD:
        try:
            return _synth_kokoro(text, cfg)
        except Exception as e:
            _degrade(e)
    try:
        return _synth_say(text, cfg)
    except Exception as e:
        print(f"[claw] TTS failed (no voice available): {e}", flush=True)
        return None


# ---- playback (one device, held open) ----

def _unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def _resolve_output_device(sd):
    """config `tts.output_device` -> a sounddevice index, or None for the system
    default. Matched by NAME (substring, case-insensitive) rather than index:
    indices are reassigned whenever a device connects or drops, so a saved index
    silently starts pointing at a different speaker."""
    want = _cfg().get("output_device")
    if not want:
        return None
    want = str(want).strip().lower()
    try:
        for i, d in enumerate(sd.query_devices()):
            if d.get("max_output_channels", 0) > 0 and want in str(d.get("name", "")).lower():
                return i
    except Exception:
        pass
    print(f"[claw] TTS: output device {want!r} not found — using system default", flush=True)
    return None


def list_devices():
    """-> {"outputs": [{index, name, default}], "inputs": [...], "selected": str|None}.
    Used by the Settings audio pickers."""
    out, ins = [], []
    try:
        import sounddevice as sd
        default_out, default_in = None, None
        try:
            default_in, default_out = sd.default.device
        except Exception:
            pass
        for i, d in enumerate(sd.query_devices()):
            name = str(d.get("name", ""))
            if d.get("max_output_channels", 0) > 0:
                out.append({"index": i, "name": name, "default": i == default_out})
            if d.get("max_input_channels", 0) > 0:
                ins.append({"index": i, "name": name, "default": i == default_in})
    except Exception as e:
        print(f"[claw] TTS: cannot enumerate audio devices ({e})", flush=True)
    return {"outputs": out, "inputs": ins, "selected": _cfg().get("output_device")}


def set_output_device(name):
    """Persist the speaker choice and drop the open stream so the NEXT utterance
    opens on the new device. `name` = '' / None -> system default."""
    config.update({"tts": {"output_device": name or None}})
    global _STREAM
    with _LOCK:
        stream, _STREAM = _STREAM, None
    if stream is not None:
        try:
            stream.abort()
            stream.close()
        except Exception:
            pass
    return True


def _target_device(sd):
    """The device the NEXT utterance should open on: the explicit config choice,
    else whatever macOS currently calls the default output."""
    pinned = _resolve_output_device(sd)
    if pinned is not None:
        return pinned
    try:
        return sd.default.device[1]      # (input, output)
    except Exception:
        return None


def _output_stream():
    """The single persistent output stream. Opened on first speech and kept —
    re-opening the device costs ~1s, and paying that between sentences is what
    made streamed speech choppy.

    But "keep it forever" was too literal: the stream stayed bound to whatever
    device was default when it FIRST opened, so plugging in headphones mid-session
    left Claw still talking to the speakers. We now re-check the target device
    between utterances (never mid-sentence) and reopen only when it actually
    moved — so the common case still pays nothing."""
    global _STREAM, _STREAM_DEV
    import sounddevice as sd
    target = _target_device(sd)

    if _STREAM is not None and target != _STREAM_DEV:
        try:
            _STREAM.abort()
            _STREAM.close()
        except Exception:
            pass
        _STREAM = None

    if _STREAM is None:
        _STREAM = sd.OutputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                                  device=target)
        _STREAM_DEV = target
    if not _STREAM.active:
        _STREAM.start()          # first use, or restart after a stop()/abort()
    return _STREAM


def _play(samples, gen):
    """Write samples to the shared stream in 100ms pieces, bailing out the moment
    stop() bumps the generation — barge-in has to feel instant."""
    global _PLAYING
    try:
        stream = _output_stream()
    except Exception as e:
        print(f"[claw] TTS: audio output unavailable ({e})", flush=True)
        return
    with _LOCK:
        _PLAYING = True
    try:
        for i in range(0, len(samples), _BLOCK):
            if gen != _GEN:      # barged-in mid-sentence
                return
            stream.write(samples[i:i + _BLOCK].reshape(-1, 1))
    except Exception:
        pass                     # stop() aborted the stream out from under the write
    finally:
        with _LOCK:
            _PLAYING = False


def _done(gen):
    """Retire one utterance. Generation-scoped: an utterance stop() already
    discarded must not decrement the count of the turn that replaced it."""
    global _PENDING
    with _LOCK:
        if gen == _GEN and _PENDING > 0:
            _PENDING -= 1


def _synth_loop():
    """Runs AHEAD of playback: sentence N+1 is rendered while sentence N plays."""
    while True:
        gen, text = _TEXT_Q.get()
        if gen != _GEN:                 # barged-in while it sat in the queue
            _done(gen)
            continue
        samples = _synth(text)
        if samples is None:
            _done(gen)
            continue
        _AUDIO_Q.put((gen, samples))


def _play_loop():
    while True:
        gen, samples = _AUDIO_Q.get()
        if gen != _GEN:                 # barged-in while it was being synthesized
            _done(gen)
            continue
        try:
            _play(samples, gen)
        finally:
            _done(gen)


def _ensure_workers():
    global _WORKERS
    with _LOCK:
        if _WORKERS:
            return
        _WORKERS = True
        threading.Thread(target=_synth_loop, name="claw-tts-synth", daemon=True).start()
        threading.Thread(target=_play_loop, name="claw-tts-play", daemon=True).start()


# ---- public API (unchanged for every existing caller) ----

def speak(text, blocking=False, queue=False):
    """
    Speak `text` aloud with the configured engine.

    blocking=True -> returns only once the speech has finished.
    queue=False   -> interrupt whatever is speaking and say this instead (the
                     long-standing behavior: two voices must never overlap).
    queue=True    -> append to the speech queue and return IMMEDIATELY. This is
                     the streaming path: callers hand us each sentence as the
                     model produces it, so Claw starts talking after the FIRST
                     sentence and the rest play back-to-back behind it.
    """
    global _PENDING
    text = clean_for_speech(text)
    if not text:
        return

    if blocking:
        stop()
        with _LOCK:
            gen = _GEN
        samples = _synth(text)
        if samples is None:
            return
        if gen != _GEN:                 # barged-in while we were synthesizing
            return
        _play(samples, gen)
        return

    if not queue:
        stop()                          # interrupt: this utterance replaces the last
    _ensure_workers()
    with _LOCK:
        _PENDING += 1
        gen = _GEN
    _TEXT_Q.put((gen, text))


def stop():
    """Kill in-flight speech and drop everything queued (barge-in: the user
    started talking over us). Instant — the generation bump invalidates the
    utterance the synth thread is working on right now, and abort() throws away
    the audio the device has already buffered."""
    global _GEN, _PENDING
    with _LOCK:
        _GEN += 1
        _PENDING = 0
        stream = _STREAM
    if stream is not None:
        try:
            stream.abort()      # silence NOW; _output_stream() restarts it later
        except Exception:
            pass
    for q in (_TEXT_Q, _AUDIO_Q):
        while True:
            try:
                q.get_nowait()
            except Empty:
                break


def is_speaking():
    """True while Claw still has anything to say (playing, synthesizing, or queued).
    The companion's VAD raises its threshold on this so Claw can't barge itself in."""
    with _LOCK:
        return _PENDING > 0 or _PLAYING


# A sentence ends at .!?… (plus any closing quote/bracket) FOLLOWED BY whitespace.
# Requiring the trailing space is what stops "3.5" being spoken as a finished
# sentence mid-number.
_SENTENCE_END = re.compile(r"[.!?…][)\"'”]*\s+")


class SentenceSpeaker:
    """
    Speaks a STREAMING reply sentence by sentence.

    Feed it deltas as the model produces them; each time a sentence completes it
    goes straight to the speech queue, so Claw starts talking on the first
    sentence while the rest is still being written — instead of the whole reply
    being read out after generation finishes (which is what made Claw feel like
    it was thinking in silence and then reciting).

    An unfinished trailing sentence is held back until flush().
    """

    def __init__(self):
        self._buf = ""
        self.spoke = False      # did we say anything at all?

    def feed(self, delta):
        self._buf += delta or ""
        while True:
            m = _SENTENCE_END.search(self._buf)
            if not m:
                return
            sentence = self._buf[:m.end()].strip()
            self._buf = self._buf[m.end():]
            if sentence:
                speak(sentence, queue=True)   # plays behind the previous one
                self.spoke = True

    def flush(self):
        """Speak whatever trails the last sentence break (end of stream)."""
        tail, self._buf = self._buf.strip(), ""
        if tail:
            speak(tail, queue=True)
            self.spoke = True


def warm():
    """
    Pre-load the neural voice (server startup, alongside stt.warm()) so the first
    reply isn't slow: ~1s to load Kokoro-82M plus a throwaway synth that compiles
    the MLX graph (first synth ~1.6s, every one after ~0.1-0.5s).
    Never raises — a cold TTS only means the first sentence lands a little later.
    """
    if _engine() != "kokoro":
        return
    try:
        _kokoro_model()
        _synth_kokoro("Ready.", _cfg())   # compiles the MLX graph; never played
    except Exception as e:
        _degrade(e)
    _ensure_workers()
