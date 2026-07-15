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
# TWO bugs behind "Claw describes its own window":
#   * Asking Claw about your screen brings Claw to the front — Electron exposes
#     nothing but close/zoom/minimise, so it read those back.
#   * Worse: in the detached packaged core, NSWorkspace.frontmostApplication()
#     FREEZES at launch-time frontmost, so it reported "Cursor" no matter what the
#     user switched to. active_app() must read LIVE (CGWindowList) and skip itself.
# CGWindowList is the primary, live, self-skipping source; NSWorkspace is fallback.

def test_active_app_reads_live_from_the_window_server_first(monkeypatch):
    from core import screen
    # CGWindowList already skips self and returns the topmost real window. If it
    # answers, NSWorkspace (which freezes in the packaged core) is never consulted.
    monkeypatch.setattr(screen, "_frontmost_via_cg",
                        lambda: {"name": "Brave Browser", "bundle_id": "", "pid": 2})
    monkeypatch.setattr(screen, "_frontmost_raw",
                        lambda: (_ for _ in ()).throw(AssertionError("frozen NSWorkspace must not be used when CG answers")))
    assert screen.active_app()["name"] == "Brave Browser"


def test_falls_back_to_nsworkspace_only_when_the_window_server_is_silent(monkeypatch):
    from core import screen
    # Quartz missing / bare desktop -> CG returns None -> NSWorkspace, if it names a
    # real (non-Claw) app.
    monkeypatch.setattr(screen, "_frontmost_via_cg", lambda: None)
    monkeypatch.setattr(screen, "_frontmost_raw",
                        lambda: {"name": "Finder", "bundle_id": "com.apple.finder", "pid": 3})
    assert screen.active_app()["name"] == "Finder"


def test_never_reports_a_frozen_claw(monkeypatch):
    from core import screen
    # The exact failure: CG silent, and NSWorkspace frozen at "Claw". Reporting
    # "Claw" would be the useless three-buttons answer — return None instead so the
    # lane says it can't see, rather than describing itself. Missing beats plausible.
    monkeypatch.setattr(screen, "_frontmost_via_cg", lambda: None)
    monkeypatch.setattr(screen, "_frontmost_raw",
                        lambda: {"name": "Claw", "bundle_id": "com.hamhey.claw", "pid": 1})
    assert screen.active_app() is None


def test_dev_electron_counts_as_self_too():
    from core import screen
    assert screen._is_self({"name": "Electron", "bundle_id": ""})
    assert screen._is_self({"name": "Claw", "bundle_id": "com.hamhey.claw"})
    assert not screen._is_self({"name": "Cursor", "bundle_id": "com.todesktop..."})
