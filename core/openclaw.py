"""
DEAD SHIM — delete this file. OpenClaw is gone.

Nothing here talks to OpenClaw any more: no `openclaw` binary, no gateway on
:18789, no ~/.openclaw/openclaw.json. The agent lane runs in-process through
core/brain.py (the official Claude Agent SDK, on the `claude` CLI's subscription
login). core/jobs.py and core/integrations.py have already been moved over.

This file exists for exactly one reason: core/router.py still does

    from . import agents, config, context, fast, jobs, memory, openclaw, skills, think

and calls openclaw.agent_turn() in the _research() fallback. Deleting the module
before that import goes would ImportError the whole server on startup, so it
forwards to core/brain.py instead of breaking.

TO FINISH THE REMOVAL — two edits in core/router.py, then `rm core/openclaw.py`:

  1. line ~45, drop `openclaw` from the import:

       from . import agents, config, context, fast, jobs, memory, skills, think

  2. in _research(), the `except Exception:` fallback — replace:

           full = openclaw.agent_turn(query, timeout=config.get("agent_timeout", 180))
           route_label = "research->agent-fallback"

     with:

           from . import brain
           full = brain.agent_turn(query, timeout=config.get("agent_timeout", 300))
           route_label = "research->agent-fallback"

     (brain.agent_turn raises BrainUnavailable/BrainError rather than returning a
     gateway error string, and quota surfaces as fast.ClaudeQuotaError — which the
     `except fast.ClaudeQuotaError` arm directly above it already handles.)
"""
from . import brain

DEFAULT_SESSION = brain.DEFAULT_SESSION


def agent_turn(message, session_id=DEFAULT_SESSION, timeout=300, thinking=None):
    """Deprecated. Forwards to core/brain.py — use brain.agent_turn() directly."""
    return brain.agent_turn(message, session_id=session_id, timeout=timeout)
