"""
macOS-only: the OS-grounding layer (NSWorkspace + the Accessibility API) and the
audio device enumeration.

These carry @pytest.mark.macos and SKIP CLEANLY on the Linux CI runner
(tests/conftest.py::pytest_collection_modifyitems). None of them call a model or
the network — they exercise the real OS bridges, which is the one thing a Linux
box cannot fake.

They must also pass on a Mac with NO permissions granted, because that is the
state every fresh install starts in: the contract for all of this is "degrade,
never raise".
"""
import sys

import pytest

pytestmark = pytest.mark.macos


def test_screen_block_returns_a_string_or_empty_never_raises():
    """context.screen_block() feeds the system prompt of three lanes. If it raises,
    every on-screen lane dies. With no Accessibility permission it must return ""."""
    from core import context
    block = context.screen_block()
    assert isinstance(block, str), type(block)


def test_frontmost_app_lookup_degrades_without_permissions():
    from core import screen
    try:
        info = screen.active_app() if hasattr(screen, "active_app") else None
    except Exception as e:
        pytest.fail(f"the frontmost-app lookup raised instead of degrading: {e!r}")
    assert info is None or isinstance(info, (str, dict))


def test_audio_device_enumeration_degrades_to_empty_lists():
    """tts.list_devices() must return the {outputs, inputs, selected} shape even when
    sounddevice is missing or CoreAudio refuses — the Settings pickers read it blind."""
    from core import tts
    devices = tts.list_devices()
    assert set(devices) == {"outputs", "inputs", "selected"}
    assert isinstance(devices["outputs"], list)
    assert isinstance(devices["inputs"], list)


def test_the_platform_really_is_darwin():
    """Sanity: if this ever runs on Linux the marker/skip wiring has broken and the
    tests above would fail for the wrong reason."""
    assert sys.platform == "darwin"


# ── REGRESSION: Claw described its OWN window ────────────────────────────────
# Asking Claw "what's on my screen" brings Claw to the front, so the frontmost
# app IS Claw — an Electron window that exposes nothing but close/zoom/minimise.
# Claw read that back ("I see three window buttons"), which is useless and looks
# broken. active_app() must skip itself and resolve to the app behind it.
# (Pure logic — no live windows needed — so it runs on any darwin box.)

def test_active_app_skips_claws_own_window_and_reports_whats_behind(monkeypatch):
    from core import screen
    monkeypatch.setattr(screen, "_frontmost_raw",
                        lambda: {"name": "Claw", "bundle_id": "com.hamhey.claw", "pid": 1})
    monkeypatch.setattr(screen, "_app_behind_self",
                        lambda: {"name": "Brave Browser", "bundle_id": "", "pid": 2})
    app = screen.active_app()
    assert app["name"] == "Brave Browser", "Claw must report what's BEHIND it, not itself"


def test_dev_electron_counts_as_self_too(monkeypatch):
    from core import screen
    # A dev checkout runs as bare "Electron" — it must be skipped just like packaged Claw.
    monkeypatch.setattr(screen, "_frontmost_raw",
                        lambda: {"name": "Electron", "bundle_id": "", "pid": 1})
    monkeypatch.setattr(screen, "_app_behind_self",
                        lambda: {"name": "Finder", "bundle_id": "com.apple.finder", "pid": 2})
    assert screen.active_app()["name"] == "Finder"


def test_when_nothing_is_behind_claw_it_honestly_reports_itself(monkeypatch):
    from core import screen
    # A real desktop can have only Claw open. Better to say "Claw" than to invent
    # an app — missing must never degrade into plausible.
    monkeypatch.setattr(screen, "_frontmost_raw",
                        lambda: {"name": "Claw", "bundle_id": "com.hamhey.claw", "pid": 1})
    monkeypatch.setattr(screen, "_app_behind_self", lambda: None)
    assert screen.active_app()["name"] == "Claw"


def test_a_normal_frontmost_app_is_returned_unchanged(monkeypatch):
    from core import screen
    monkeypatch.setattr(screen, "_frontmost_raw",
                        lambda: {"name": "Safari", "bundle_id": "com.apple.Safari", "pid": 3})
    # _app_behind_self must NOT even be consulted for a non-self app
    monkeypatch.setattr(screen, "_app_behind_self",
                        lambda: (_ for _ in ()).throw(AssertionError("should not run")))
    assert screen.active_app()["name"] == "Safari"
