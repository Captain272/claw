"""
Think-mode system prompt — agentic reasoning adapted for voice.

Encodes the discipline from docs/agent-playbook.md (classify → gather → plan →
execute → verify) without repo-editing instructions. Used by the `think` lane
when the user asks to reason deeply ("think about…", "figure out why…").
"""
from . import config, context


# Speech-first rules on top of the agent-playbook discipline.
_THINK_SUFFIX = """
You are in THINK mode — the user wants careful reasoning, not a one-liner.

Process:
1. Classify what they're really asking (question vs task vs debug).
2. Gather: use Read/WebSearch tools when facts are missing — do not guess versions
   or current events.
3. Reason step by step internally, then answer.

Output for VOICE:
- Lead with the conclusion in one plain sentence.
- Follow with the 2–4 most useful supporting points — no markdown headers.
- End with a line: SUMMARY: <one short sentence Claw will speak aloud>
- Never use emojis.
"""


def system_prompt(query=None):
    """Think-lane system string: personal context + playbook discipline."""
    return context.system_prompt(query) + _THINK_SUFFIX
