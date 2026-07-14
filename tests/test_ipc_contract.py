"""
The Python <-> Electron boundary. Nothing tests this today, and it is exactly the
kind of seam where a rename lands silently.

Two contracts cross this line:

  1. THE OVERLAY TARGET CONTRACT. core/router.py emits `targets` (and the legacy
     `point`); voice-app/electron/overlay.ts declares `OverlayTarget` and draws
     them. Neither side imports the other. If Python starts emitting `label` as
     `caption`, nothing anywhere fails — the boxes just stop having captions, in
     production, silently.

  2. THE IPC CHANNELS. preload.ts is the only bridge between the renderer and the
     main process. A channel the renderer sends on but nobody handles is a dead
     button; a channel main sends on but preload never listens to is a notch that
     never updates. Both fail quietly.

These are STATIC tests: they read the TypeScript as text rather than run it, so
they need no node, no build, and they run in the default offline suite. They do
NOT modify voice-app/ (another agent owns it) — they only hold it to the contract
the Python side is already shipping.
"""
import pathlib
import re

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
ELECTRON = REPO / "voice-app" / "electron"

pytestmark = pytest.mark.skipif(
    not ELECTRON.is_dir(), reason="voice-app/electron is not present in this checkout")


def _read(name):
    p = ELECTRON / name
    if not p.exists():
        pytest.skip(f"{p} not present")
    return p.read_text()


# ==========================================================================
# 1. The overlay target contract.
# ==========================================================================
# Every key core/router.py can put in a target dict. Sourced from _point() /
# _guide() / _with_targets() and the RESPONSE CONTRACT block at the top of
# core/router.py.
ROUTER_TARGET_KEYS = {"x", "y", "w", "h", "label", "kind", "step"}
REQUIRED_TARGET_KEYS = {"x", "y"}          # a target with no point is not a target


def _overlay_target_fields():
    """Parse the OverlayTarget interface out of overlay.ts."""
    src = _read("overlay.ts")
    m = re.search(r"interface\s+OverlayTarget\s*\{(.*?)\}", src, re.S)
    assert m, "overlay.ts no longer declares an OverlayTarget interface"
    body = m.group(1)
    fields = {}
    for line in body.splitlines():
        fm = re.match(r"\s*(\w+)(\??)\s*:", line)
        if fm:
            fields[fm.group(1)] = fm.group(2) == "?"   # name -> optional?
    return fields


def test_the_overlay_declares_every_key_the_router_can_emit():
    """
    If Python emits a key the overlay has never heard of, the overlay drops it.
    `kind` and `step` are how the guide lane numbers a sequence and how the
    overlay chooses a tight BOX over a pulsing RING — losing them is a visible
    regression that no Python test would ever catch.
    """
    declared = set(_overlay_target_fields())
    missing = ROUTER_TARGET_KEYS - declared
    assert not missing, (
        f"core/router.py emits target keys the Electron overlay does not declare: "
        f"{sorted(missing)}. They will be silently dropped on the floor. "
        f"Add them to OverlayTarget in voice-app/electron/overlay.ts.")


def test_the_overlay_requires_x_and_y_and_treats_the_rest_as_optional():
    """w/h are present ONLY when a real AX frame is known — the overlay must not
    require them, or every vision-located target stops being drawn."""
    fields = _overlay_target_fields()
    for key in REQUIRED_TARGET_KEYS:
        assert key in fields, f"OverlayTarget dropped the required key {key!r}"
        assert fields[key] is False, f"{key} must NOT be optional — it defines the target"
    for key in ("w", "h", "label", "kind", "step"):
        if key in fields:
            assert fields[key] is True, (
                f"OverlayTarget.{key} is required, but core/router.py only sets it "
                f"sometimes (w/h exist only for AX hits). Vision targets would be "
                f"dropped or mis-typed.")


def test_the_overlay_still_accepts_the_legacy_single_point():
    """`point` is the back-compat key older clients read. core/router.py still sets
    it on every point/guide result, so the overlay must still normalise it."""
    src = _read("overlay.ts")
    assert re.search(r"opts\??\.\s*x", src) and re.search(r"opts\??\.\s*y", src), (
        "overlay.ts no longer normalises a legacy single {x, y} payload, but "
        "core/router.py still emits `point` alongside `targets`.")


def test_the_overlay_filters_out_non_finite_coordinates():
    """A NaN from a bad vision hit must not become a box drawn at the origin."""
    src = _read("overlay.ts")
    assert "Number.isFinite" in src, (
        "overlay.ts no longer guards target coordinates with Number.isFinite — a NaN "
        "will be drawn as a box at (0,0)")


def test_the_router_contract_block_still_documents_targets():
    """The Python side's contract is documented in core/router.py's header. If that
    goes, the two sides have nothing holding them together."""
    src = (REPO / "core" / "router.py").read_text()
    assert "RESPONSE CONTRACT" in src
    for key in ("targets", "point"):
        assert key in src


# ==========================================================================
# 2. The IPC channel contract.
# ==========================================================================
def _main_process_sources():
    return {p.name: p.read_text() for p in ELECTRON.glob("*.ts")}


def _channels(pattern, text):
    return set(re.findall(pattern, text))


def test_every_channel_the_renderer_invokes_has_a_handler():
    """
    preload.ts `ipcRenderer.invoke('x')` with no `ipcMain.handle('x')` anywhere is a
    promise that never resolves — a Settings pane that spins forever.
    """
    preload = _read("preload.ts")
    invoked = _channels(r"ipcRenderer\.invoke\(\s*'([^']+)'", preload)
    main_src = "\n".join(_main_process_sources().values())
    handled = _channels(r"ipcMain\.handle\(\s*'([^']+)'", main_src)

    orphans = invoked - handled
    assert not orphans, (
        f"the renderer invokes these channels but nothing in the main process handles "
        f"them: {sorted(orphans)} — each is a promise that never resolves.")


def test_every_channel_the_renderer_sends_has_a_listener():
    """`ipcRenderer.send('x')` with no `ipcMain.on('x')` is a dead button."""
    preload = _read("preload.ts")
    sent = _channels(r"ipcRenderer\.send\(\s*'([^']+)'", preload)
    main_src = "\n".join(_main_process_sources().values())
    listened = _channels(r"ipcMain\.on\(\s*'([^']+)'", main_src)

    orphans = sent - listened
    assert not orphans, (
        f"the renderer sends on these channels but the main process never listens: "
        f"{sorted(orphans)} — each is a dead button.")


# LIVE BUG, found by this test. `dev:error-log` is pushed by
# voice-app/electron/errorLogger.ts (`mainWin.webContents.send('dev:error-log', entry)`,
# with the comment "Send to renderer") and NOTHING listens for it — not preload.ts,
# not any renderer file. Every error entry is pushed straight onto the floor, so the
# in-app error surface receives nothing, forever. Pinned below rather than hidden.
KNOWN_ORPHAN_PUSH_CHANNELS = {"dev:error-log"}


def _orphan_push_channels():
    main_src = "\n".join(
        src for name, src in _main_process_sources().items() if name != "preload.ts")
    pushed = _channels(r"webContents\.send\(\s*'([^']+)'", main_src)
    received = _channels(r"ipcRenderer\.on\(\s*'([^']+)'", _read("preload.ts"))
    return pushed - received


def test_no_NEW_channel_is_pushed_into_the_void():
    """
    `webContents.send('notch:state')` that preload never `ipcRenderer.on`s is a notch
    that silently stops updating. This is the exact shape of the overlay/notch bugs
    that are invisible until someone looks at the screen.

    Known-dead channels are listed above and pinned separately — this guards against
    NEW ones.
    """
    orphans = _orphan_push_channels() - KNOWN_ORPHAN_PUSH_CHANNELS
    assert not orphans, (
        f"the main process pushes these channels but preload.ts exposes no listener "
        f"for them: {sorted(orphans)} — the renderer can never receive them.")


@pytest.mark.xfail(strict=True, reason=(
    "LIVE BUG (voice-app/electron/errorLogger.ts:41) — `dev:error-log` is sent to the "
    "renderer ('// Send to renderer') but NOTHING listens for it anywhere in voice-app: "
    "preload.ts exposes no ipcRenderer.on for it, and no renderer file references it. "
    "Every error entry is pushed onto the floor and the in-app error surface stays empty. "
    "FIX: either expose it in preload.ts (onErrorLog: cb => ipcRenderer.on('dev:error-log', "
    "...)) and consume it in the renderer, or delete the send and keep getRecentErrors()."))
def test_every_channel_main_pushes_is_exposed_to_the_renderer():
    assert not _orphan_push_channels()


def test_the_overlay_and_notch_channels_are_actually_wired():
    """A named guard on the two surfaces this task cares about, so a refactor that
    quietly drops them fails here rather than on the user's screen."""
    main_src = "\n".join(_main_process_sources().values())
    for channel in ("overlay:highlight", "overlay:clear", "notch:state", "notch:ready"):
        assert f"'{channel}'" in main_src, (
            f"the {channel!r} IPC channel is gone — the overlay/notch is dead")


def test_preload_is_the_only_bridge():
    """contextBridge, not a leaked ipcRenderer. If `nodeIntegration` ever comes back
    or ipcRenderer is exposed raw, the renderer can send on ANY channel."""
    preload = _read("preload.ts")
    assert "contextBridge.exposeInMainWorld" in preload
    assert not re.search(r"exposeInMainWorld\(\s*['\"][^'\"]+['\"]\s*,\s*ipcRenderer\s*\)",
                         preload), "ipcRenderer is exposed to the renderer wholesale"
