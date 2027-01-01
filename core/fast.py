"""
Fast path with multi-provider failover + Brave-grounded research.

chat()     -> tries each provider in the llm_chain until one answers. A capped or
              dead provider (429/401/5xx/timeout) is skipped, not fatal.
research() -> Brave web search (their key) + summarize via the chain. No dependency
              on any single LLM provider's web feature, so research stays up.
"""
import json
import os
import re
import subprocess
import tempfile
import urllib.parse
import urllib.request

import requests

from . import config, creds


class AllProvidersFailed(RuntimeError):
    pass


class ClaudeQuotaError(RuntimeError):
    """
    The Claude subscription is out of quota (session/usage limit). Raised instead
    of returning the CLI's limit notice, so a quota outage degrades down the
    provider chain instead of being SPOKEN as if it were the answer. `reset`
    carries the reset time (e.g. "4:50am") when the notice mentioned one.
    """
    def __init__(self, message, reset=None):
        super().__init__(message)
        self.reset = reset


class ClaudeAuthError(ClaudeQuotaError):
    """
    The Claude sign-in is dead (expired OAuth token, HTTP 401). The CLI reports it the
    same way it reports a dry quota: as ordinary assistant TEXT ("Failed to
    authenticate. API Error: 401 OAuth access token has expired…") with exit code 0.

    A SUBCLASS of ClaudeQuotaError on purpose. Every lane already knows that a quota
    notice is not an answer — it degrades down the provider chain and, when nothing is
    left, speaks one honest sentence. A dead sign-in needs exactly that handling and
    must not need fifteen new `except` clauses to get it; only the sentence differs
    (router._quota_reply, jobs.py). Before this existed the error text was returned as
    the agent's ANSWER, spoken aloud, and recorded by background agents as a success.
    """


# The CLI's sign-in failures. Read from the HEAD of the text only — see _quota_check.
_AUTH_RE = re.compile(
    r"failed to authenticate|oauth (?:access )?token has expired"
    r"|re-authenticate to continue|api error: 401|invalid api key|please run /login",
    re.IGNORECASE,
)


# Known phrasings of the CLI's out-of-quota notices (tolerant; they change).
_QUOTA_RE = re.compile(
    r"hit your session limit|out of extra usage|usage limit|resets\s*\d|please upgrade",
    re.IGNORECASE,
)
_QUOTA_RESET_RE = re.compile(r"resets\s+(?:at\s+)?(\d[\w:]*(?:\s*[ap]\.?m\.?)?)", re.IGNORECASE)


def _quota_check(text):
    """
    Raise ClaudeQuotaError when `text` is the CLI's quota/limit notice rather
    than an answer. Notices are short one-liners — the length guard keeps a real
    answer that merely *discusses* usage limits from tripping the regex.
    """
    text = (text or "").strip()
    # A sign-in failure LEADS the text (and may trail a JSON error body, so it is
    # longer than a quota one-liner): match the head, cap the whole.
    if text and len(text) < 600 and _AUTH_RE.search(text[:160]):
        raise ClaudeAuthError(text[:200])
    if text and len(text) < 300 and _QUOTA_RE.search(text):
        m = _QUOTA_RESET_RE.search(text)
        raise ClaudeQuotaError(text[:200], reset=m.group(1).strip() if m else None)


# Public alias: core/brain.py runs the agent lane through the Claude Agent SDK, and
# a dry subscription surfaces there too. It must degrade into the SAME spoken quota
# sentence as every other lane rather than announcing a stack trace — so the one
# definition of "is this an answer or a limit notice?" lives here and is shared.
quota_check = _quota_check


def _cli_cmd(prompt, extra=None):
    """
    Build a `claude -p` command with the model tier pinned from config
    (`cli_model`) — voice replies must never ride the CLI's default tier.
    Test hook: CLAW_FAKE_QUOTA=1 simulates a dry subscription (raises
    ClaudeQuotaError before spawning) — used by the B1 quota exit test only.
    """
    if os.environ.get("CLAW_FAKE_QUOTA"):
        raise ClaudeQuotaError(
            "You've hit your session limit (CLAW_FAKE_QUOTA test hook) · resets 4:50am",
            reset="4:50am")
    cmd = ["claude", "-p", prompt, "--model", str(config.get("cli_model", "sonnet"))]
    return cmd + (extra or [])


def _providers():
    """Expand the llm_chain into (name, base_url, model, key) attempts."""
    out = []
    for p in config.get("llm_chain", []):
        for key in creds.get_keys(p["key_env"]):
            out.append((p["name"], p["base_url"].rstrip("/"), p["model"], key))
    return out


def _call(base_url, model, key, messages, timeout):
    payload = {"model": model, "messages": messages}
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        # OpenRouter likes these; harmless elsewhere.
        "HTTP-Referer": "https://claw.local",
        "X-Title": "Claw Core",
    }
    r = requests.post(f"{base_url}/chat/completions", json=payload, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()


def claude_cli(system, user, history=None, timeout=120):
    """
    No-key fallback: the local `claude` CLI, which uses the user's Claude subscription
    (OAuth) — no API key, nothing to expire, no per-token credits. Slower than a hosted
    API (~5s) but always available. One-shot: history is folded into the prompt.
    """
    parts = [system]
    for m in (history or []):
        parts.append(f"{m['role'].upper()}: {m['content']}")
    parts.append(f"USER: {user}")
    prompt = "\n\n".join(parts)
    # run in a neutral cwd so it doesn't load this repo's CLAUDE.md / project context
    proc = subprocess.run(
        _cli_cmd(prompt), capture_output=True, text=True,
        timeout=timeout, cwd=tempfile.gettempdir(),
    )
    out = (proc.stdout or "").strip()
    # a quota notice is NOT an answer — raise so the chain degrades honestly
    _quota_check(out)
    _quota_check((proc.stderr or "").strip())
    if proc.returncode != 0:
        raise AllProvidersFailed(
            f"claude cli exit {proc.returncode}: {(proc.stderr or '')[-200:]}")
    if not out:
        raise AllProvidersFailed(f"claude cli empty: {proc.stderr[-200:]}")
    return out


_STREAM_HOLDBACK = 160  # chars withheld until we know the reply isn't a quota notice

# The `claude` CLI can prepend a <system-reminder> block to its FIRST text delta.
# Deltas are SPOKEN — so without this, Claw reads the harness's private note to
# itself out loud ("Whenever you provide a bulleted or numbered list, yo…").
# It's scaffolding, not an answer; it never reaches the user.
_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>\s*",
                          re.DOTALL | re.IGNORECASE)
_REMINDER_OPEN_RE = re.compile(r"<system-reminder>", re.IGNORECASE)
_REMINDER_MAX = 4000    # give up waiting for a close tag rather than buffer forever


def _scrub_reminders(text):
    """Strip complete <system-reminder> blocks. An UNCLOSED one at the end (we
    flushed mid-block) is cut from the opening tag on — better to lose a few
    words than to speak the scaffolding."""
    text = _REMINDER_RE.sub("", text)
    m = _REMINDER_OPEN_RE.search(text)
    return text[:m.start()] if m else text


def _reminder_incomplete(buffer):
    """True while a reminder block is open and might still close — hold the flush."""
    return (_REMINDER_OPEN_RE.search(buffer)
            and "</system-reminder>" not in buffer.lower()
            and len(buffer) < _REMINDER_MAX)


def claude_cli_stream(system, user, history=None):
    """
    Streaming variant of claude_cli: yields text deltas as the model generates
    (--output-format stream-json --include-partial-messages). Falls back to one
    final chunk if the CLI version emits no partial deltas. Raises on no output.
    The first ~160 chars are buffered so a quota/limit notice (always short) is
    raised as ClaudeQuotaError instead of streamed to the speaker.
    """
    parts = [system]
    for m in (history or []):
        parts.append(f"{m['role'].upper()}: {m['content']}")
    parts.append(f"USER: {user}")
    prompt = "\n\n".join(parts)
    proc = subprocess.Popen(
        _cli_cmd(prompt, ["--output-format", "stream-json",
                          "--include-partial-messages", "--verbose"]),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        cwd=tempfile.gettempdir(),
    )
    yielded = False
    result_text = ""
    buffer = ""       # held-back head of the reply (quota-notice guard)
    flushed = False
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if obj.get("type") == "stream_event":
                ev = obj.get("event") or {}
                if ev.get("type") == "content_block_delta":
                    delta = ev.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        if flushed:
                            yielded = True
                            yield delta["text"]
                        else:
                            buffer += delta["text"]
                            _quota_check(buffer)
                            if _reminder_incomplete(buffer):
                                continue      # wait for </system-reminder> to land
                            if len(buffer) >= _STREAM_HOLDBACK:
                                cleaned = _scrub_reminders(buffer)
                                flushed = True
                                buffer = ""
                                if cleaned:
                                    yielded = True
                                    yield cleaned
            elif obj.get("type") == "result":
                result_text = (obj.get("result") or "").strip()
    finally:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    stderr_txt = ""
    if proc.returncode:
        stderr_txt = (proc.stderr.read() if proc.stderr else "") or ""
    # a quota notice may land as the buffered head, the final result, or stderr
    _quota_check(buffer or result_text)
    _quota_check(stderr_txt)
    buffer = _scrub_reminders(buffer)
    if buffer:  # short reply that never reached the flush threshold
        yielded = True
        yield buffer
    if not yielded:
        result_text = _scrub_reminders(result_text)
        if not result_text:
            raise AllProvidersFailed(f"claude cli stream empty: {stderr_txt[-200:]}")
        yield result_text


def _think_cli_cmd(prompt, extra=None):
    """Like _cli_cmd but uses `think_model` (heavier tier for reasoning)."""
    if os.environ.get("CLAW_FAKE_QUOTA"):
        raise ClaudeQuotaError(
            "You've hit your session limit (CLAW_FAKE_QUOTA test hook) · resets 4:50am",
            reset="4:50am")
    model = config.get("think_model") or config.get("cli_model", "sonnet")
    cmd = ["claude", "-p", prompt, "--model", str(model)]
    return cmd + (extra or [])


def _think_cli_extra():
    """Tool + directory grants for think-mode agentic reads."""
    tools = str(config.get("think_tools", "Read,WebSearch"))
    extra = ["--allowedTools", tools, "--permission-mode", "bypassPermissions"]
    vault = config.load().get("vault_path")
    if vault:
        extra += ["--add-dir", os.path.expanduser(vault)]
    return extra


def claude_cli_think(system, user, history=None, timeout=None):
    """
    Think-mode CLI call: heavier model + Read/WebSearch tools, longer budget.
    Subscription auth — no API key.
    """
    timeout = timeout or int(config.get("think_timeout", 120))
    parts = [system]
    for m in (history or []):
        parts.append(f"{m['role'].upper()}: {m['content']}")
    parts.append(f"USER: {user}")
    prompt = "\n\n".join(parts)
    proc = subprocess.run(
        _think_cli_cmd(prompt, _think_cli_extra()),
        capture_output=True, text=True, timeout=timeout, cwd=tempfile.gettempdir(),
    )
    out = (proc.stdout or "").strip()
    _quota_check(out)
    _quota_check((proc.stderr or "").strip())
    if proc.returncode != 0:
        raise AllProvidersFailed(
            f"claude think exit {proc.returncode}: {(proc.stderr or '')[-200:]}")
    if not out:
        raise AllProvidersFailed(f"claude think empty: {proc.stderr[-200:]}")
    return out


def claude_cli_think_stream(system, user, history=None):
    """Streaming think-mode — same tools/model as claude_cli_think."""
    parts = [system]
    for m in (history or []):
        parts.append(f"{m['role'].upper()}: {m['content']}")
    parts.append(f"USER: {user}")
    prompt = "\n\n".join(parts)
    stream_extra = ["--output-format", "stream-json",
                    "--include-partial-messages", "--verbose"] + _think_cli_extra()
    proc = subprocess.Popen(
        _think_cli_cmd(prompt, stream_extra),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        cwd=tempfile.gettempdir(),
    )
    yielded = False
    result_text = ""
    buffer = ""
    flushed = False
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if obj.get("type") == "stream_event":
                ev = obj.get("event") or {}
                if ev.get("type") == "content_block_delta":
                    delta = ev.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        if flushed:
                            yielded = True
                            yield delta["text"]
                        else:
                            buffer += delta["text"]
                            _quota_check(buffer)
                            if _reminder_incomplete(buffer):
                                continue      # wait for </system-reminder> to land
                            if len(buffer) >= _STREAM_HOLDBACK:
                                cleaned = _scrub_reminders(buffer)
                                flushed = True
                                buffer = ""
                                if cleaned:
                                    yielded = True
                                    yield cleaned
            elif obj.get("type") == "result":
                result_text = (obj.get("result") or "").strip()
    finally:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    stderr_txt = ""
    if proc.returncode:
        stderr_txt = (proc.stderr.read() if proc.stderr else "") or ""
    _quota_check(buffer or result_text)
    _quota_check(stderr_txt)
    if buffer:
        yielded = True
        yield buffer
    if not yielded:
        if not result_text:
            raise AllProvidersFailed(f"claude think stream empty: {stderr_txt[-200:]}")
        yield result_text


def think(system, user, history=None, timeout=None):
    """
    Think-mode completion. CLI+tools first; on failure inject Brave hits and
    fall back to the keyed chain (same as chat, longer timeout).
    """
    timeout = timeout or int(config.get("think_timeout", 120))
    if config.get("prefer_claude_cli", False):
        try:
            return claude_cli_think(system, user, history=history, timeout=timeout)
        except ClaudeQuotaError:
            raise
        except Exception:
            pass
    # degraded think: web-grounded chat without tools
    hits = brave_search(user)
    if hits:
        sources = "\n".join(
            f"[{i+1}] {h['title']} — {h['url']}\n{h['description']}"
            for i, h in enumerate(hits)
        )
        system = system + "\n\nWeb results (cite as [n]):\n" + sources
    return chat(system, user, history=history, timeout=timeout)


def think_stream(system, user, history=None):
    """Streaming think — CLI stream when available, else one blocking chunk."""
    if config.get("prefer_claude_cli", False):
        try:
            yield from claude_cli_think_stream(system, user, history=history)
            return
        except ClaudeQuotaError:
            raise
        except Exception:
            pass
    yield think(system, user, history=history)


def chat_stream(system, user, history=None):
    """
    Streaming completion: yields text deltas. True token streaming on the claude
    CLI path; the keyed-chain fallback yields the whole reply as a single chunk
    (still correct, just not incremental). Same failover order as chat().
    """
    if config.get("prefer_claude_cli", False):
        try:
            yield from claude_cli_stream(system, user, history=history)
            return
        except Exception:
            # includes ClaudeQuotaError: chat() below runs the keyed chain and
            # re-raises the quota error only if EVERYTHING else is dry too.
            pass
    yield chat(system, user, history=history)


def chat(system, user, timeout=60, history=None):
    """
    Completion via the provider chain; first success wins. Falls back to the local
    `claude` CLI (subscription, no key) when every keyed provider is down/dry.
    `history` -> prior [{role, content}] turns, woven in for conversation (companion mode).
    """
    # When keys are dead/dry, skip the keyed chain entirely (avoids ~30s of timeouts)
    # and run straight on the Claude subscription via the CLI.
    quota = None  # remembered so a dry subscription surfaces honestly at the end
    if config.get("prefer_claude_cli", False):
        try:
            return claude_cli(system, user, history=history)
        except ClaudeQuotaError as e:
            quota = e   # subscription is out of quota -> try keyed providers below
        except Exception:
            pass        # subscription path failed -> try keyed providers below

    messages = [{"role": "system", "content": system}]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": user})
    errors = []
    for name, base_url, model, key in _providers():
        try:
            return _call(base_url, model, key, messages, timeout)
        except Exception as e:
            errors.append(f"{name}: {type(e).__name__} {str(e)[:80]}")
            continue
    # all keyed providers failed (e.g. expired keys) -> use the Claude subscription
    if quota is None and config.get("claude_cli_fallback", True):
        try:
            return claude_cli(system, user, history=history)
        except ClaudeQuotaError as e:
            quota = e
        except Exception as e:
            errors.append(f"claude-cli: {type(e).__name__} {str(e)[:80]}")
    if quota is not None:
        # EVERYTHING is dry and the subscription hit its limit — propagate the
        # quota error so the router can speak one honest sentence about it.
        raise quota
    raise AllProvidersFailed("; ".join(errors) or "no providers configured")


# ---- Research: Brave search + summarize ----

def brave_search(query, count=None):
    """Web results from Brave. Returns [] on any error (key invalid, quota, etc.)."""
    key = creds.get(config.get("brave_key_env", "BRAVE_API_KEY"))
    if not key:
        return []
    count = count or config.get("brave_results", 6)
    url = config.get("brave_endpoint") + "?" + urllib.parse.urlencode({"q": query, "count": count})
    req = urllib.request.Request(url, headers={"Accept": "application/json", "X-Subscription-Token": key})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read())
    except Exception:
        return []
    results = (data.get("web") or {}).get("results") or []
    return [
        {"title": r.get("title", ""), "url": r.get("url", ""), "description": r.get("description", "")}
        for r in results[:count]
    ]


def claude_cli_vision(system, user, image_path, timeout=150):
    """
    No-key vision: the `claude` CLI reads the screenshot via its Read tool and answers,
    using the Claude subscription. Slower (~10-15s, agentic read) but no API key needed.
    """
    prompt = f"{system}\n\nImage file to look at: {image_path}\n\n{user}"
    proc = subprocess.run(
        _cli_cmd(prompt, ["--allowedTools", "Read", "--permission-mode",
                          "bypassPermissions", "--add-dir", os.path.dirname(image_path)]),
        capture_output=True, text=True, timeout=timeout, cwd=tempfile.gettempdir(),
    )
    out = (proc.stdout or "").strip()
    _quota_check(out)
    _quota_check((proc.stderr or "").strip())
    if not out:
        raise AllProvidersFailed(f"claude cli vision empty: {proc.stderr[-200:]}")
    return out


def vision_chat(system, user, image_path, timeout=90):
    """
    Answer a question about an on-screen image. Prefers the keyless Claude CLI when
    prefer_claude_cli is set (dead keys), else an OpenRouter vision model, with the
    CLI as a final fallback.
    """
    import base64
    import pathlib

    if config.get("prefer_claude_cli", False):
        try:
            return claude_cli_vision(system, user, image_path)
        except Exception:
            pass  # fall through to keyed vision

    keys = creds.get_keys("OPENROUTER_API_KEY")
    model = config.get("vision_model", "google/gemini-2.5-flash")
    if keys:
        data = base64.b64encode(pathlib.Path(image_path).read_bytes()).decode()
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": [
                {"type": "text", "text": user},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}},
            ]},
        ]
        for key in keys:
            try:
                return _call("https://openrouter.ai/api/v1", model, key, messages, timeout)
            except Exception:
                continue
    # last resort: keyless CLI vision
    return claude_cli_vision(system, user, image_path)


def _sonar(system, user, timeout):
    """OpenRouter's web-native model — used when Brave is unavailable."""
    keys = creds.get_keys("OPENROUTER_API_KEY")
    if not keys:
        raise AllProvidersFailed("no OpenRouter key for sonar")
    model = config.get("sonar_model", "perplexity/sonar")
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    last = None
    for key in keys:
        try:
            return _call("https://openrouter.ai/api/v1", model, key, messages, timeout)
        except Exception as e:
            last = e
    raise AllProvidersFailed(f"sonar failed: {last}")


def research(system, user, timeout=90):
    """
    Web-grounded answer, degrading gracefully:
      1. Brave search (your key) + summarize via the chain — cited.
      2. perplexity/sonar via OpenRouter — web-native fallback.
      3. plain chain — answer from model knowledge (clearly the weakest).
    """
    hits = brave_search(user)
    if hits:
        sources = "\n".join(
            f"[{i+1}] {h['title']} — {h['url']}\n{h['description']}" for i, h in enumerate(hits)
        )
        grounded = f"{system}\n\nWeb results (cite as [n] with the URL where useful):\n{sources}"
        return chat(grounded, user, timeout=timeout)
    try:
        return _sonar(system, user, timeout)
    except Exception:
        return chat(system + "\n\n(No live web access; answer from knowledge and say so if unsure.)",
                    user, timeout=timeout)
