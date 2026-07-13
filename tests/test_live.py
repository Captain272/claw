"""
LIVE tests — these call the real `claude` CLI on the user's subscription.

*** THEY BURN QUOTA. THEY ARE DESELECTED BY DEFAULT AND MUST STAY THAT WAY. ***

pytest.ini sets `addopts = -m "not live"`, and CI asserts that line is still there.
Run them only when you deliberately mean to:

    ./scripts/test.sh --live
    make test-live

The autouse network/CLI guards in conftest.py step aside for `live`-marked tests —
they are the ONLY tests permitted to reach the outside world.

Keep this file tiny. Its job is to answer "is the CLI wired up at all?", not to
test behaviour — behaviour is covered by the offline suite, for free.
"""
import pytest

pytestmark = pytest.mark.live


def test_claude_cli_is_installed_and_answers():
    """The keyless spine: `claude -p` on the user's subscription, no API key."""
    from core import fast
    reply = fast.claude_cli(
        system="Reply with exactly one word.",
        user="Say the word: pong",
        timeout=60,
    )
    assert isinstance(reply, str) and reply.strip()
    assert "pong" in reply.lower()


def test_the_fast_lane_end_to_end():
    from core import router
    r = router.answer("what is 2 plus 2", lane="fast")
    for key in ("route", "answer", "speak", "note_path"):
        assert key in r
    assert "4" in r["answer"] or "four" in r["answer"].lower()
