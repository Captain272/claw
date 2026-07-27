"""
CDP browser harness — attaches to the user's real browser and drives the DOM.

The live websocket/browser isn't exercised here; _Session is mocked so what's under
test is the command plumbing and the DOM-find JavaScript is at least well-formed.
"""
import json
import core.browser as browser


class _FakeSession:
    """Records CDP calls and returns canned evaluate() results."""
    last = None
    eval_result = {"found": True, "label": "Compose"}

    def __init__(self, *a, **k):
        _FakeSession.last = self
        self.calls = []

    def call(self, method, params=None):
        self.calls.append((method, params))
        return {}

    def evaluate(self, expression):
        self.calls.append(("evaluate", expression))
        return _FakeSession.eval_result

    def close(self):
        pass


def _patch(monkeypatch, result=None):
    monkeypatch.setattr(browser, "_pages",
                        lambda: [{"webSocketDebuggerUrl": "ws://x", "type": "page"}])
    monkeypatch.setattr(browser, "_Session", _FakeSession)
    if result is not None:
        # set after construction via the class default
        _FakeSession.eval_result = result


def test_click_runs_a_dom_find(monkeypatch):
    _patch(monkeypatch, {"found": True, "label": "Compose"})
    r = browser.click("compose")
    assert r["found"] is True and r["label"] == "Compose"
    # it evaluated a DOM query containing the target text
    ev = [c for c in _FakeSession.last.calls if c[0] == "evaluate"][0][1]
    assert "compose" in ev.lower() and "click()" in ev


def test_type_into_a_named_field_focuses_and_fires_events(monkeypatch):
    _patch(monkeypatch, {"found": True, "label": "Search"})
    browser.type_text("hello", into="search")
    ev = [c for c in _FakeSession.last.calls if c[0] == "evaluate"][0][1]
    assert "focus()" in ev and "input" in ev and "hello" in ev


def test_navigate_uses_page_navigate(monkeypatch):
    _patch(monkeypatch)
    browser.navigate("example.com")
    methods = [c[0] for c in _FakeSession.last.calls]
    assert "Page.navigate" in methods


def test_read_text_returns_page_body(monkeypatch):
    _patch(monkeypatch, "Example Domain body text")
    assert "Example Domain" in browser.read_text()


def test_open_tab_and_navigate_prefix_https(monkeypatch):
    seen = {}
    monkeypatch.setattr(browser, "_http",
                        lambda path, method="GET": seen.update(path=path, method=method) or {})
    browser.open_tab("github.com")
    assert "https" in seen["path"] and seen["method"] == "PUT"


def test_ensure_browser_refuses_to_kill_a_running_browser_silently(monkeypatch):
    monkeypatch.setattr(browser, "available", lambda: False)
    import subprocess
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: type("R", (), {"returncode": 0})())  # pgrep -> running
    try:
        browser.ensure_browser("Brave Browser", quit_running=False)
        assert False, "should have refused"
    except browser.BrowserUnavailable as e:
        assert "Quit it" in str(e) or "debug port" in str(e)
