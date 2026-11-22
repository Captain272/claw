"""
Finding the mouse-controller — the Swift helper Claw clicks and types with.

REGRESSION. The path was derived from __file__:

    pathlib.Path(__file__).parent.parent / "voice-app" / "resources" / "bin" / ...

which is right in a dev checkout and WRONG in the packaged app, where core lives
inside PyInstaller's _internal/ and the helper ships with the Electron bundle:

    .../Claw.app/Contents/Resources/core-dist/claw-core/_internal/core/pointer.py
    .../Claw.app/Contents/Resources/bin/mouse-controller          <- the real one

So every click, every point, every autofill keystroke died with ENOENT in the
packaged build while working perfectly in dev — the worst kind of bug, because
it is invisible until you ship. This is the test that would have caught it.
"""
import pathlib

import pytest

from core import pointer


def test_dev_checkout_finds_the_helper_next_to_the_repo(tmp_path, monkeypatch):
    # Rebuild the shape of a dev checkout rather than relying on the real one:
    # voice-app/resources/bin/ is a gitignored BUILD ARTIFACT (compiled Swift,
    # macOS only), so on a fresh clone — and on the Linux CI runner — it is not
    # there. The thing under test is the path derivation, not whether this
    # machine happens to have run `npm run compile:native`.
    repo = tmp_path / "repo"
    helper = repo / "voice-app" / "resources" / "bin" / "mouse-controller"
    helper.parent.mkdir(parents=True)
    helper.write_text("#!/bin/sh\n")
    helper.chmod(0o755)
    (repo / "core").mkdir()

    monkeypatch.delenv("CLAW_MOUSE_CONTROLLER", raising=False)
    monkeypatch.setattr("sys.executable", str(tmp_path / "venv" / "bin" / "python"))
    monkeypatch.setattr(pointer, "__file__", str(repo / "core" / "pointer.py"))

    found = pointer.mouse_bin()
    assert found is not None, "dev checkout should find voice-app/resources/bin/"
    assert found == helper.resolve()
    assert found.is_file()


def test_packaged_layout_resolves_into_the_app_bundle(tmp_path, monkeypatch):
    # Rebuild the shape of a real Claw.app.
    resources = tmp_path / "Claw.app" / "Contents" / "Resources"
    helper = resources / "bin" / "mouse-controller"
    helper.parent.mkdir(parents=True)
    helper.write_text("#!/bin/sh\n")
    helper.chmod(0o755)

    core_exe = resources / "core-dist" / "claw-core" / "claw-core"
    core_exe.parent.mkdir(parents=True)
    core_exe.write_text("")
    monkeypatch.setattr("sys.executable", str(core_exe))

    assert pointer.mouse_bin() == helper


def test_an_explicit_override_wins(tmp_path, monkeypatch):
    helper = tmp_path / "mouse-controller"
    helper.write_text("#!/bin/sh\n")
    monkeypatch.setenv("CLAW_MOUSE_CONTROLLER", str(helper))
    assert pointer.mouse_bin() == helper


def test_a_missing_helper_is_reported_not_faked(tmp_path, monkeypatch):
    """Claw must SAY it cannot click — never report a click it did not make.

    A pretended action is the same lie as an invented fact.
    """
    monkeypatch.setenv("CLAW_MOUSE_CONTROLLER", str(tmp_path / "nope"))
    monkeypatch.setattr("sys.executable", str(tmp_path / "fake" / "exe"))
    monkeypatch.setattr(
        pointer, "_bin_candidates", lambda: iter([tmp_path / "nope"]))

    assert pointer.mouse_bin() is None
    with pytest.raises(pointer.MouseControllerMissing):
        pointer._run("click", 10, 10)
