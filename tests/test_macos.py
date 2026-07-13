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
