"""
Session memory: a short rolling trail of turns persists across launches so the brain can
pick up where it left off, capped so it never bloats the prompt.
"""
import core.session_log as sl
import core.config as config


def _vault(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "load", lambda: {"vault_path": str(tmp_path), "notes_subdir": "claw"})


def test_log_and_recent_roundtrip(monkeypatch, tmp_path):
    _vault(monkeypatch, tmp_path)
    sl.log_turn("open youtube", "Opened YouTube.", stamp=1_700_000_000)
    sl.log_turn("what's my next task", "You have 2 open tasks.", stamp=1_700_000_060)
    r = sl.recent()
    assert "open youtube" in r and "next task" in r
    assert "→ Opened YouTube." in r          # outcome captured


def test_empty_user_text_is_skipped(monkeypatch, tmp_path):
    _vault(monkeypatch, tmp_path)
    sl.log_turn("", "ignored", stamp=1_700_000_000)
    assert sl.recent() == ""


def test_rolls_off_old_turns(monkeypatch, tmp_path):
    _vault(monkeypatch, tmp_path)
    for i in range(sl._MAX_TURNS + 15):
        sl.log_turn(f"request number {i}", "ok", stamp=1_700_000_000 + i)
    lines = [ln for ln in sl.recent(n=999).splitlines() if ln.strip()]
    assert len(lines) <= sl._MAX_TURNS               # capped on disk
    assert "request number 0" not in sl.recent(n=999)  # oldest rolled off


def test_recent_limits_injection(monkeypatch, tmp_path):
    _vault(monkeypatch, tmp_path)
    for i in range(20):
        sl.log_turn(f"turn {i}", "ok", stamp=1_700_000_000 + i)
    assert len([l for l in sl.recent(n=5).splitlines() if l.strip()]) == 5


def test_long_text_is_trimmed(monkeypatch, tmp_path):
    _vault(monkeypatch, tmp_path)
    sl.log_turn("x" * 500, "y" * 500, stamp=1_700_000_000)
    line = sl.recent()
    assert "…" in line and len(line) < 600         # both sides trimmed
