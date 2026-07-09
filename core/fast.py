"""
Fast path with multi-provider failover + Brave-grounded research.

chat()     -> tries each provider in the llm_chain until one answers. A capped or
              dead provider (429/401/5xx/timeout) is skipped, not fatal.
research() -> Brave web search (their key) + summarize via the chain. No dependency
              on any single LLM provider's web feature, so research stays up.
"""
import json
import subprocess
import tempfile
import urllib.parse
import urllib.request

import requests

from . import config, creds


class AllProvidersFailed(RuntimeError):
    pass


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
        ["claude", "-p", prompt], capture_output=True, text=True,
        timeout=timeout, cwd=tempfile.gettempdir(),
    )
    out = (proc.stdout or "").strip()
    if not out:
        raise AllProvidersFailed(f"claude cli empty: {proc.stderr[-200:]}")
    return out


def claude_cli_stream(system, user, history=None):
    """
    Streaming variant of claude_cli: yields text deltas as the model generates
    (--output-format stream-json --include-partial-messages). Falls back to one
    final chunk if the CLI version emits no partial deltas. Raises on no output.
    """
    parts = [system]
    for m in (history or []):
        parts.append(f"{m['role'].upper()}: {m['content']}")
    parts.append(f"USER: {user}")
    prompt = "\n\n".join(parts)
    proc = subprocess.Popen(
        ["claude", "-p", prompt, "--output-format", "stream-json",
         "--include-partial-messages", "--verbose"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        cwd=tempfile.gettempdir(),
    )
    yielded = False
    result_text = ""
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
                        yielded = True
                        yield delta["text"]
            elif obj.get("type") == "result":
                result_text = (obj.get("result") or "").strip()
    finally:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    if not yielded:
        if not result_text:
            err = (proc.stderr.read() if proc.stderr else "") or ""
            raise AllProvidersFailed(f"claude cli stream empty: {err[-200:]}")
        yield result_text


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
            pass  # fall back to the blocking path below
    yield chat(system, user, history=history)


def chat(system, user, timeout=60, history=None):
    """
    Completion via the provider chain; first success wins. Falls back to the local
    `claude` CLI (subscription, no key) when every keyed provider is down/dry.
    `history` -> prior [{role, content}] turns, woven in for conversation (companion mode).
    """
    # When keys are dead/dry, skip the keyed chain entirely (avoids ~30s of timeouts)
    # and run straight on the Claude subscription via the CLI.
    if config.get("prefer_claude_cli", False):
        try:
            return claude_cli(system, user, history=history)
        except Exception:
            pass  # subscription path failed -> try keyed providers below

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
    if config.get("claude_cli_fallback", True):
        try:
            return claude_cli(system, user, history=history)
        except Exception as e:
            errors.append(f"claude-cli: {type(e).__name__} {str(e)[:80]}")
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
    import os
    prompt = f"{system}\n\nImage file to look at: {image_path}\n\n{user}"
    proc = subprocess.run(
        ["claude", "-p", prompt, "--allowedTools", "Read",
         "--permission-mode", "bypassPermissions", "--add-dir", os.path.dirname(image_path)],
        capture_output=True, text=True, timeout=timeout, cwd=tempfile.gettempdir(),
    )
    out = (proc.stdout or "").strip()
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
