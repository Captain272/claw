"""
Second-brain sync: mirror OpenClaw's workspace memory into the Obsidian vault.

OpenClaw keeps who-you-are + long-term memory as markdown in its workspace
(USER.md, IDENTITY.md, SOUL.md, MEMORY.md, memory/YYYY-MM-DD.md). We copy those
into <vault>/claw/_openclaw/ as linked notes so Claw's recall + search cover one
unified graph — what OpenClaw knows and what Claw has saved live together.

One-way (OpenClaw -> vault) by design: the vault is the readable graph; OpenClaw
remains the source of truth for its own files. Safe to run repeatedly (idempotent).
"""
import pathlib

from . import config


def _mirror_dir():
    c = config.load()
    vault = pathlib.Path(c["vault_path"]).expanduser()
    d = vault / c.get("notes_subdir", "claw") / "_openclaw"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_mirror(dst, source_path, body):
    fm = (
        "---\n"
        "type: openclaw-memory\n"
        f"source: {source_path}\n"
        "synced_by: claw\n"
        "---\n\n"
        f"> Mirrored from OpenClaw — edit the source, not this file.\n\n"
    )
    dst.write_text(fm + body)


def sync_openclaw_memory():
    """Refresh the mirror. Returns the number of files synced."""
    c = config.load()
    ws = pathlib.Path(c.get("openclaw_workspace", "~/.openclaw/workspace")).expanduser()
    if not ws.exists():
        return 0
    out = _mirror_dir()
    n = 0

    for name in c.get("openclaw_sync_files", []):
        src = ws / name
        if src.exists():
            _write_mirror(out / f"openclaw-{name}", str(src), src.read_text(errors="ignore"))
            n += 1

    mem_dir = ws / c.get("openclaw_sync_memory_dir", "memory")
    if mem_dir.is_dir():
        for src in sorted(mem_dir.glob("*.md")):
            _write_mirror(out / f"openclaw-mem-{src.name}", str(src), src.read_text(errors="ignore"))
            n += 1
    return n


if __name__ == "__main__":
    print(f"synced {sync_openclaw_memory()} OpenClaw memory files into the vault")
