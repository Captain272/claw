"""
Speech gate: energy still guards the floor; a real VAD refines what counts as speech
above it, and the gate degrades cleanly to energy-only when no VAD is installed.
"""
import numpy as np

from core import vad

RATE = 16000
FRAME = (np.zeros(480, dtype=np.int16)).tobytes()   # 30ms @ 16k


def test_below_threshold_is_never_speech():
    g = vad.SpeechGate(RATE)
    # energy under the floor → not speech, regardless of VAD backend
    assert g.is_speech(FRAME, energy=10.0, threshold=100.0) is False


def test_energy_only_fallback_treats_loud_as_speech(monkeypatch):
    g = vad.SpeechGate(RATE)
    g._vad = None                     # force the no-VAD fallback path
    assert g.is_speech(FRAME, energy=500.0, threshold=100.0) is True


def test_neural_backend_can_reject_loud_non_speech(monkeypatch):
    g = vad.SpeechGate(RATE)

    class _FakeVad:
        def is_speech(self, frame, rate):
            return False              # loud, but not voiced (music/hum)
    g._vad = _FakeVad()
    # clears the energy floor, but the speech model vetoes it
    assert g.is_speech(FRAME, energy=9999.0, threshold=100.0) is False


def test_bad_frame_size_trusts_energy(monkeypatch):
    g = vad.SpeechGate(RATE)

    class _Boom:
        def is_speech(self, frame, rate):
            raise ValueError("bad frame length")
    g._vad = _Boom()
    assert g.is_speech(FRAME, energy=500.0, threshold=100.0) is True


def test_neural_property_reflects_backend():
    g = vad.SpeechGate(RATE)
    g._vad = object()
    assert g.neural is True
    g._vad = None
    assert g.neural is False
