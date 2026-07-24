"""
OCR locator ranking — the perception tier between AX and the vision model.

Apple Vision OCR reads the text actually on screen and hands back real boxes, so
"click Compose" is resolved by FINDING the word, not by a model guessing pixels
(which is what put clicks at (400,39) in the logs). The live Vision call isn't
exercised here — _ocr_rank is the pure matching + coordinate math, which is where
the correctness lives.
"""
from core import pointer


def test_ocr_rank_picks_the_matching_line_and_flips_to_top_left():
    lines = [
        ("Compose", (0.05, 0.80, 0.12, 0.06)),   # normalized, bottom-left origin
        ("Send",    (0.45, 0.10, 0.08, 0.05)),
        ("Inbox",   (0.02, 0.90, 0.09, 0.05)),
    ]
    hits = pointer._ocr_rank("click the compose button", lines, 1440, 900, max_n=1)
    assert hits and hits[0]["label"] == "Compose"
    assert hits[0]["kind"] == "ocr"
    # center-x = (0.05 + 0.12/2) * 1440 ; y flipped: (1 - 0.80 - 0.06/2) * 900
    assert hits[0]["x"] == round((0.05 + 0.06) * 1440)
    assert hits[0]["y"] == round((1 - 0.80 - 0.03) * 900)
    assert "w" in hits[0] and "h" in hits[0]          # OCR gives a real box, not a ring


def test_ocr_rank_returns_nothing_when_no_line_matches():
    lines = [("Reload", (0.1, 0.1, 0.1, 0.05)), ("Bookmarks", (0.3, 0.1, 0.2, 0.05))]
    assert pointer._ocr_rank("the compose button", lines, 1440, 900) == []


def test_ocr_rank_prefers_the_exact_label_over_a_partial():
    lines = [
        ("Send later", (0.1, 0.5, 0.2, 0.05)),
        ("Send",       (0.5, 0.5, 0.08, 0.05)),
    ]
    hits = pointer._ocr_rank("send", lines, 1000, 800, max_n=2)
    assert hits[0]["label"] == "Send"                 # exact beats "Send later"
