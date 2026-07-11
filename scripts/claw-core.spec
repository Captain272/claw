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
from PyInstaller.utils.hooks import collect_all, collect_submodules

repo = os.path.abspath(os.path.join(SPECPATH, ".."))

datas = [
    # bundled default config template (core/config.py first-run writer)
    (os.path.join(repo, "core", "default_config.yaml"), "core"),
]
binaries = []
hiddenimports = []

# Packages with data files / dynamic imports that static analysis misses.
# mlx ships Metal shader libraries (lib/mlx.metallib) as package data — the
# documented PyInstaller x MLX risk; collect_all brings them along.
for pkg in ("mlx", "parakeet_mlx", "librosa", "soundfile", "huggingface_hub", "dacite"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# uvicorn/fastapi pick loops+protocols at runtime via string lookups.
hiddenimports += collect_submodules("uvicorn")
hiddenimports += ["fastapi", "python_multipart", "multipart", "yaml", "requests"]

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
