"""
Package entry: `python -m core` — and the PyInstaller entry script for the
packaged claw-core binary (scripts/build-core.sh). Absolute import on purpose:
PyInstaller runs this file as a top-level script, where relative imports fail.
"""
from core.server import main

if __name__ == "__main__":
    main()
