# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for the packaged Claw Core binary (REVAMP Phase A3).
#
# One-FOLDER build (dist goes to <repo>/core-dist/claw-core/) — onefile would
# unpack MLX's Metal libraries on every launch. Built by scripts/build-core.sh;
# shipped inside Claw.app as extraResources "core-dist" (electron-builder.yml).
#
# STT model weights are NOT bundled: parakeet-mlx downloads them from the
# HuggingFace hub on first use. The Electron launcher points HF_HOME at
# ~/.claw/models for packaged builds so the download lands in a user dir.

import os
from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

repo = os.path.abspath(os.path.join(SPECPATH, ".."))

datas = [
    # bundled default config template (core/config.py first-run writer)
    (os.path.join(repo, "core", "default_config.yaml"), "core"),
    # bundled first-party skills (core/skills.py seeds these into ~/.claw/skills/
    # on first run — without them the Skills gallery ships empty)
    (os.path.join(repo, "core", "skills_seed"), os.path.join("core", "skills_seed")),
]
binaries = []
hiddenimports = []

# Packages with data files / dynamic imports that static analysis misses.
# mlx ships Metal shader libraries (lib/mlx.metallib) as package data — the
# documented PyInstaller x MLX risk; collect_all brings them along.
#
# The voice half is the fragile part and every entry below is load-bearing:
#   sounddevice  ships its own libportaudio dylib as package DATA — miss it and
#                the packaged Claw is silent (it would still "speak", to nothing).
#   kokoro_mlx   the neural voice itself.
#   misaki       kokoro's English G2P. Imported LAZILY inside generate(), so static
#                analysis never sees it; without it kokoro raises and Claw degrades
#                to the robotic `say` voice — the exact regression we just fixed.
#   spacy/thinc/en_core_web_sm  misaki's POS tagger. spacy resolves its pipelines
#                through entry points, hence copy_metadata below.
# NOTE: webrtcvad (core/vad.py's neural gate) is NOT collected here — the hooks-contrib
# hook-webrtcvad.py is incompatible with the webrtcvad-wheels build and breaks the whole
# freeze. vad.py already degrades cleanly to the energy gate when the module is absent, so
# the packaged core uses energy VAD; the source/dev run uses the neural one. See _internal
# hook fix as a future task before re-adding it.
for pkg in ("mlx", "parakeet_mlx", "librosa", "soundfile", "huggingface_hub", "dacite",
            "sounddevice", "kokoro_mlx", "misaki", "spacy", "thinc", "en_core_web_sm"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# spacy/catalogue look their registries up through installed-distribution metadata,
# which PyInstaller does not ship by default.
for pkg in ("spacy", "thinc", "catalogue", "en_core_web_sm"):
    try:
        datas += copy_metadata(pkg)
    except Exception:
        pass

# uvicorn/fastapi pick loops+protocols at runtime via string lookups.
hiddenimports += collect_submodules("uvicorn")
hiddenimports += ["fastapi", "python_multipart", "multipart", "yaml", "requests"]
# core/browser.py imports websocket-client lazily (CDP transport) — not statically
# visible. A bare hiddenimport misses its submodules (_core/_app/_abnf/…), so collect
# the whole package. (websocket-client imports as 'websocket', NOT the 'websockets' lib.)
hiddenimports += [m for m in collect_submodules("websocket") if ".tests" not in m]

# core/screen.py and core/pointer.py read macOS through pyobjc, and import these
# INSIDE functions (so the AX walk / OCR stay optional and fail soft) — invisible to
# static analysis. Without them the packaged Claw can name the frontmost app and
# nothing else: no window title, no URL, no elements, no boxes, no OCR.
# Vision + CoreML + Cocoa power core/pointer.py's ocr_targets() (Apple Vision OCR).
hiddenimports += ["AppKit", "ApplicationServices", "Quartz", "Foundation", "objc",
                  "Vision", "CoreML", "Cocoa"]

# core/brain.py imports the Claude Agent SDK lazily (inside _sdk(), so a missing SDK
# fails soft with a sentence instead of killing startup) — which also makes it
# invisible to PyInstaller's static analysis. Without this the packaged Claw ships
# with NO agent lane at all. mcp is the SDK's own transport dep, pulled the same way.
hiddenimports += collect_submodules("claude_agent_sdk")
hiddenimports += collect_submodules("mcp")

a = Analysis(
    [os.path.join(repo, "core", "__main__.py")],
    pathex=[repo],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # heavyweight things Claw Core never imports
        "tkinter", "matplotlib", "PyQt5", "PySide6", "IPython", "pytest",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="claw-core",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="claw-core",
)
