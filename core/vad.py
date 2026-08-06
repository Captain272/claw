"""
Speech gate — is THIS frame speech?

The old loop trusted raw RMS energy: anything louder than the noise floor counted as
speech. That trips on music, a TV, a fan, a keyboard — and, worst, on Claw's own voice.
A real VAD is a speech model, not a loudness meter: it tells voiced speech apart from
noise at the same volume.

This wraps WebRTC's VAD (Google's, battle-tested, MIT, C-fast) — its native frame sizes
are exactly ours (10/20/30 ms @ 8/16/32/48 kHz), so it drops straight in. If it isn't
installed we degrade to the energy threshold and behave exactly as before. The interface
is model-agnostic on purpose: a future silero/onnx backend slots in behind `is_speech`
with no caller change.

Energy still guards the floor (a near-silent frame is never speech); the VAD only refines
what counts as speech ABOVE the floor. That combination is what makes barge-in robust —
Claw's own playback and room noise stop tripping the gate.
"""
from .log import get_logger

log = get_logger(__name__)


class SpeechGate:
    def __init__(self, rate, aggressiveness=2):
        self.rate = int(rate)
        self._vad = None
        try:
            import webrtcvad
            # 0 = least aggressive (more speech), 3 = most aggressive (more noise rejected)
            self._vad = webrtcvad.Vad(max(0, min(3, int(aggressiveness))))
            log.info("vad: WebRTC VAD active (aggressiveness=%d)", aggressiveness)
        except Exception as e:
            log.info("vad: WebRTC VAD unavailable (%s) — using energy gate", e)

    @property
    def neural(self):
        """True when a real speech model backs the gate (vs pure energy)."""
        return self._vad is not None

    def is_speech(self, frame, energy, threshold):
        """Is this 16-bit PCM `frame` speech? `energy` (its RMS) must clear `threshold`
        first — that keeps the silence floor — then the VAD decides voiced vs noise."""
        if energy <= threshold:
            return False
        if self._vad is None:
            return True                      # energy-only fallback: loud == speech
        try:
            return self._vad.is_speech(frame, self.rate)
        except Exception:
            return True                      # bad frame size etc. → trust energy
