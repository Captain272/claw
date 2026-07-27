"""
The operator loop — Computer-Use-style screenshot -> act -> verify -> repeat.

The live screen isn't touched here: screenshot / OCR / the model call / the pointer
primitives are all mocked, so what's under test is the loop control, action parsing,
and execute-dispatch — where the correctness lives.
"""
import core.operator as operator
from core import pointer, fast, router


def _script(monkeypatch, replies, ocr=None):
    """Wire the loop up to a fixed sequence of model replies and no real I/O."""
    monkeypatch.setattr(operator, "SETTLE_S", 0)
    monkeypatch.setattr(pointer, "screenshot", lambda: "/tmp/fake.png")
    monkeypatch.setattr(pointer, "ocr_all",
                        lambda p, max_n=50: ocr or [{"x": 100, "y": 50, "w": 60, "h": 20, "label": "Search"}])
    it = iter(replies)
    monkeypatch.setattr(fast, "vision_chat", lambda s, u, img: next(it))


def test_operator_runs_to_done(monkeypatch):
    log = {"clicks": [], "typed": []}
    _script(monkeypatch, [
        '{"action":"click","target":"Search"}',
        '{"action":"type","text":"cats"}',
        '{"action":"done","note":"searched cats"}',
    ])
    monkeypatch.setattr(pointer, "point_to",
                        lambda t, **k: log["clicks"].append(t) or {"found": True, "action": "click"})
    monkeypatch.setattr(pointer, "type_value",
                        lambda t, sensitive=False: log["typed"].append(t) or True)
    r = operator.run("search cats", max_steps=5)
    assert r["ok"] is True
    assert r["message"] == "searched cats"
    assert log["clicks"] == ["Search"] and log["typed"] == ["cats"]
    assert len(r["steps"]) == 3


def test_operator_reports_missing_screen_recording(monkeypatch):
    monkeypatch.setattr(operator, "SETTLE_S", 0)
    monkeypatch.setattr(pointer, "screenshot", lambda: None)
    r = operator.run("do a thing")
    assert r["ok"] is False and "Screen Recording" in r["error"]


def test_operator_stops_on_fail(monkeypatch):
    _script(monkeypatch, ['{"action":"fail","note":"the button is not here"}'])
    r = operator.run("click the nonexistent button")
    assert r["ok"] is False and r["error"] == "the button is not here"


def test_operator_runs_out_of_steps(monkeypatch):
    # never says done -> bounded by the step budget, doesn't loop forever
    _script(monkeypatch, ['{"action":"scroll","dy":-100}'] * 10)
    monkeypatch.setattr(pointer, "scroll", lambda dy, dx=0: True)
    r = operator.run("scroll forever", max_steps=3)
    assert r["ok"] is False and "3 steps" in r["error"]
    assert len(r["steps"]) == 3


def test_parse_action_pulls_json_out_of_prose():
    assert operator._parse_action('Sure: {"action":"click","target":"OK"} done')["target"] == "OK"


def test_parse_action_degrades_to_fail_on_garbage():
    assert operator._parse_action("no json at all")["action"] == "fail"
    assert operator._parse_action('{"nope":1}')["action"] == "fail"


def test_execute_dispatch(monkeypatch):
    seen = {}
    monkeypatch.setattr(pointer, "point_to", lambda t, **k: seen.update(click=t) or {"found": True})
    monkeypatch.setattr(pointer, "click_point", lambda x, y: seen.update(xy=(x, y)) or True)
    monkeypatch.setattr(pointer, "type_value", lambda t, sensitive=False: seen.update(typed=t) or True)
    monkeypatch.setattr(pointer, "press_key", lambda k: seen.update(key=k) or True)
    monkeypatch.setattr(pointer, "scroll", lambda dy, dx=0: seen.update(scroll=dy) or True)
    assert operator._execute({"action": "click", "target": "Compose"}) and seen["click"] == "Compose"
    assert operator._execute({"action": "click", "x": 5, "y": 6}) and seen["xy"] == (5, 6)
    assert operator._execute({"action": "type", "text": "hi"}) and seen["typed"] == "hi"
    assert operator._execute({"action": "key", "keys": "enter"}) and seen["key"] == "enter"
    assert operator._execute({"action": "scroll", "dy": -50}) and seen["scroll"] == -50


def test_router_routes_multistep_and_ordinal_tasks_to_operate():
    assert router.classify("play the second video") == "operate"
    assert router.classify("open youtube and search for cats") == "operate"
    assert router.classify("click the submit button") == "point"   # single click stays point


def test_scroll_lane_routes_and_acts(monkeypatch):
    from core import router, driver
    calls = {}
    monkeypatch.setattr(driver, "enabled", lambda: True)
    monkeypatch.setattr(driver, "scroll", lambda direction="down", amount=3, by="line": calls.update(d=direction, a=amount) or True)
    assert router.classify("scroll down") == "scroll"
    assert router.classify("page up") == "scroll"
    assert router.classify("scroll to the part where he rides the bike") == "operate"
    r = router.answer("scroll a bit down")
    assert r["route"] == "scroll" and calls["d"] == "down"
    assert "scrolled" in r["answer"].lower()
