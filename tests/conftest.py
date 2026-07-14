"""
Test harness for Claw Core.

THREE INVARIANTS, enforced here so no individual test has to remember them:

  1. HOME IS FAKE.  Every path Claw writes (~/.claw/config.yaml, ~/.claw/skills,
     ~/.claw/agents, the Obsidian vault) is rehomed into a tmp dir BEFORE `core`
     is imported. A test run must never touch the real vault or the real skill
     library.
  2. NO NETWORK.  requests is hard-blocked. Anything that reaches for the network
     in the default suite is a bug in the code under test, not in the test.
  3. NO `claude` CLI.  The user's subscription quota is scarce and they have hit
     their weekly cap. subprocess is blocked for any command that looks like the
     CLI; tests that genuinely need it are marked `live` and deselected by default
     (see pytest.ini `addopts = -m "not live"`).

TTS is stubbed too — not to dodge a dependency, but because a test suite that
talks out loud through the user's speakers is a hostile test suite.
"""
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent

# --------------------------------------------------------------------------
# (1) HOME must be fake BEFORE core.config computes anything. conftest is
#     imported before any test module, so this runs before `import core.*`.
# --------------------------------------------------------------------------
REAL_HOME = pathlib.Path(os.environ.setdefault("PYTEST_REAL_HOME",
                                               os.path.expanduser("~")))
"""The user's ACTUAL home, captured before we rehome it.

Only `live` tests may use this, and only to reach the real ~/.claw that the running
packaged app is serving from. Everything else in the suite must go nowhere near it:
the offline suite writes to the fake HOME below, and that is not negotiable.

Stashed in the environment, and that is load-bearing rather than cosmetic. A test
doing `from tests.conftest import REAL_HOME` imports this file a SECOND time under a
different module name (`tests.conftest`, alongside pytest's own `conftest`), which
RE-EXECUTES it — and by then HOME is already the fake one, so a plain
`expanduser("~")` would quietly resolve to the temp dir. setdefault() makes the
capture idempotent across that re-import. (CLAW_DIR below survives for the same
reason: it is derived from PYTEST_CLAW_HOME, not from HOME.)
"""

_HOME = pathlib.Path(
    os.environ.get("PYTEST_CLAW_HOME")
    or __import__("tempfile").mkdtemp(prefix="claw-test-home-")
)
os.environ["HOME"] = str(_HOME)
os.environ["PYTEST_CLAW_HOME"] = str(_HOME)
# Never let a real key leak into a test run: creds.py reads these.
for _k in ("SUPERMEMORY_API_KEY", "OPENROUTER_API_KEY", "BRAVE_API_KEY",
           "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "PERPLEXITY_API_KEY"):
    os.environ.pop(_k, None)

VAULT = _HOME / "vault"
CLAW_DIR = _HOME / ".claw"
(VAULT / "claw").mkdir(parents=True, exist_ok=True)
CLAW_DIR.mkdir(parents=True, exist_ok=True)

# --------------------------------------------------------------------------
# The test config. Built from the repo's real config.yaml so the suite tests the
# REAL trigger lists (the point/recall/capture triggers are the thing under test
# — a hand-written fixture list would prove nothing), with only the paths and the
# outbound integrations overridden.
# --------------------------------------------------------------------------
import yaml  # noqa: E402


def _write_test_config():
    raw = yaml.safe_load((REPO / "config.yaml").read_text()) or {}
    raw.update({
        "vault_path": str(VAULT),
        # TWO profiles, two homes — do not merge these keys.
        #   user_profile_path -> TIER 0: the PROSE identity (markdown, always injected)
        #   profile_path      -> TIER 2: the STRUCTURED store (yaml, typed into forms)
        # The suite used to point `profile_path` at USER.md, so profile_store was
        # handed a markdown file to parse as YAML and quietly read as empty — the
        # tests would have passed while the thing under test was mis-wired.
        "user_profile_path": str(VAULT / "USER.md"),
        "profile_path": str(CLAW_DIR / "profile.yaml"),
        "skills_dir": str(CLAW_DIR / "skills"),
        "agents_dir": str(CLAW_DIR / "agents"),
        "mcp_config_path": str(CLAW_DIR / "mcp.json"),
        "memory_backend": "vault",     # never reach for supermemory in the suite
        "lane_classifier_url": None,   # classify() must stay PURE + offline
        # A syntactically valid but dead URL. The backend tests stub requests.post,
        # so nothing is ever sent; if anything DID try, the network guard blocks it.
        # (Don't set this to None: config.get() returns a present-but-None value
        # rather than the default, and the backend then does None.rstrip().)
        "supermemory_base_url": "http://127.0.0.1:9",
    })
    # per-key path overrides that only exist once another agent lands them
    for key, val in (("autofill_labels_path", CLAW_DIR / "form_labels.yaml"),
                     ("autofill_session_path", CLAW_DIR / "autofill_session.json")):
        if key in raw:
            raw[key] = str(val)
    path = CLAW_DIR / "config.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True))
    return path


CONFIG_PATH = _write_test_config()


@pytest.fixture(autouse=True)
def _fresh_config():
    """config.load() is lru_cached; a test that calls config.update() must not
    leak its patch into the next test."""
    from core import config
    config.load.cache_clear()
    yield
    config.load.cache_clear()


# --------------------------------------------------------------------------
# (2) + (3) The guards. Autouse: opt OUT with @pytest.mark.live, never opt in.
# --------------------------------------------------------------------------
class NetworkBlocked(RuntimeError):
    pass


class ClaudeCLIBlocked(RuntimeError):
    pass


# The `claude` CLI is the ONLY external binary the brain shells out to now — both the
# fast lane (core/fast.py `claude -p`) and the agent lane (core/brain.py, via the
# Claude Agent SDK, which spawns the same CLI). A test must never reach the real one:
# it costs the user's subscription quota and makes the suite non-hermetic.
# ("openclaw" used to be here too; OpenClaw is gone.)
_CLI_NAMES = ("claude",)


def _looks_like_cli(cmd):
    if isinstance(cmd, (list, tuple)):
        head = str(cmd[0]) if cmd else ""
    else:
        head = str(cmd)
    exe = pathlib.PurePath(head.split()[0]).name if head.split() else ""
    return exe in _CLI_NAMES or any(f" {n} " in f" {head} " for n in _CLI_NAMES)


@pytest.fixture(autouse=True)
def _no_network_no_cli(request, monkeypatch):
    if request.node.get_closest_marker("live"):
        yield
        return

    import requests

    def _blocked(*a, **k):
        raise NetworkBlocked(
            "network access in the default suite — mock it, or mark the test @pytest.mark.live"
        )

    monkeypatch.setattr(requests.sessions.Session, "request", _blocked)
    monkeypatch.setattr(requests, "get", _blocked, raising=False)
    monkeypatch.setattr(requests, "post", _blocked, raising=False)

    real_run, real_popen = subprocess.run, subprocess.Popen

    def _guard_run(cmd, *a, **k):
        if _looks_like_cli(cmd):
            raise ClaudeCLIBlocked(
                f"the `claude` CLI would have been invoked ({cmd!r}) — that burns the "
                f"user's subscription quota. Mock it, or mark the test @pytest.mark.live"
            )
        return real_run(cmd, *a, **k)

    def _guard_popen(cmd, *a, **k):
        if _looks_like_cli(cmd):
            raise ClaudeCLIBlocked(
                f"the `claude` CLI would have been invoked ({cmd!r}) — that burns the "
                f"user's subscription quota. Mock it, or mark the test @pytest.mark.live"
            )
        return real_popen(cmd, *a, **k)

    monkeypatch.setattr(subprocess, "run", _guard_run)
    monkeypatch.setattr(subprocess, "Popen", _guard_popen)
    yield


@pytest.fixture(autouse=True)
def _silent_tts(request, monkeypatch):
    """No audio out of a test run, and no MLX/kokoro model load."""
    if request.node.get_closest_marker("live"):
        yield
        return
    from core import tts

    spoken = []
    monkeypatch.setattr(tts, "speak", lambda text, **k: spoken.append(text))
    monkeypatch.setattr(tts, "stop", lambda: None)
    monkeypatch.setattr(tts, "is_speaking", lambda: False)

    class _Speaker:
        def __init__(self):
            self.spoke = False

        def feed(self, delta):
            self.spoke = True
            spoken.append(delta)

        def flush(self):
            pass

    monkeypatch.setattr(tts, "SentenceSpeaker", _Speaker)
    tts.spoken_in_test = spoken   # tests can read what would have been said
    yield


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------
@pytest.fixture
def client(monkeypatch):
    """FastAPI TestClient over the real app — the contract every client depends on.

    In-process ASGI: no socket is opened, so the network guard stays armed.

    The app's startup hook warms the STT (parakeet-mlx) and TTS (kokoro) models and
    syncs the OpenClaw memory mirror. That is right in production and wrong in a test:
    it loads ~GBs of MLX weights and reaches for the network. Stubbed — the model
    warm-up has no bearing on the HTTP contract.
    """
    from fastapi.testclient import TestClient
    from core import server, stt, sync, tts

    monkeypatch.setattr(stt, "warm", lambda: None)
    monkeypatch.setattr(tts, "warm", lambda: None)
    monkeypatch.setattr(sync, "sync_openclaw_memory", lambda *a, **k: 0)
    monkeypatch.setattr(server, "_resync_loop", lambda: None)

    with TestClient(server.app) as c:
        yield c


@pytest.fixture
def skills_dir(tmp_path, monkeypatch):
    """An empty, isolated skill library for this one test."""
    from core import config, skills
    d = tmp_path / "skills"
    d.mkdir()
    monkeypatch.setattr(skills, "skills_dir", lambda: d)
    monkeypatch.setattr(skills, "seed_defaults", lambda: None)
    monkeypatch.setattr(skills, "_state_path", lambda: tmp_path / "skills.state.json")
    return d


@pytest.fixture
def fake_llm(monkeypatch):
    """
    Deterministic stand-in for every model call the router can make.

    Returns a recorder whose `.reply` you set, and whose `.calls` you assert on.
    The point is that no test in the default suite may reach a real model — and
    that a test can prove WHAT was put in front of the model (the fast lane
    fabricated a recruiter because nothing ever asserted on its system prompt).
    """
    from core import fast

    class Fake:
        def __init__(self):
            self.reply = "An answer.\nSUMMARY: An answer."
            self.calls = []
            self.raises = None

        def _record(self, kind, system, user, **k):
            self.calls.append({"kind": kind, "system": system, "user": user, **k})
            if self.raises:
                raise self.raises
            return self.reply

        def chat(self, system, user, timeout=60, history=None):
            return self._record("chat", system, user, history=history)

        def think(self, system, user, history=None, timeout=None):
            return self._record("think", system, user, history=history)

        def research(self, system, user, timeout=90):
            return self._record("research", system, user)

        def vision_chat(self, system, user, image_path, timeout=90):
            return self._record("vision", system, user, image_path=image_path)

        def chat_stream(self, system, user, history=None):
            self._record("chat_stream", system, user, history=history)
            yield self.reply

        def think_stream(self, system, user, history=None):
            self._record("think_stream", system, user, history=history)
            yield self.reply

    f = Fake()
    monkeypatch.setattr(fast, "chat", f.chat)
    monkeypatch.setattr(fast, "think", f.think)
    monkeypatch.setattr(fast, "research", f.research)
    monkeypatch.setattr(fast, "vision_chat", f.vision_chat)
    monkeypatch.setattr(fast, "chat_stream", f.chat_stream)
    monkeypatch.setattr(fast, "think_stream", f.think_stream)
    return f


@pytest.fixture
def no_screen(monkeypatch):
    """No screenshot, no Accessibility permission, no OS context — the state a
    fresh install is in before the user grants anything."""
    from core import context
    monkeypatch.setattr(context, "screen_block", lambda *a, **k: "")
    return None


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "live: needs the real `claude` CLI / network / audio. "
                   "Burns subscription quota — DESELECTED by default.")
    config.addinivalue_line(
        "markers", "macos: needs macOS APIs (Accessibility, NSWorkspace, `say`).")


def pytest_collection_modifyitems(config, items):
    skip_not_mac = pytest.mark.skip(reason="macOS-only (Accessibility / NSWorkspace)")
    for item in items:
        if "macos" in item.keywords and sys.platform != "darwin":
            item.add_marker(skip_not_mac)


def pytest_sessionfinish(session, exitstatus):
    if os.environ.get("PYTEST_CLAW_KEEP_HOME"):
        return
    shutil.rmtree(_HOME, ignore_errors=True)
