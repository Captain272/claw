"""
cua-driver executor — background input. subprocess is mocked; what's tested is the
call plumbing, the points->pixels scaling, and the secret-safety contract.
"""
import json
import core.driver as driver


class _Run:
    def __init__(self, stdout="", rc=0):
        self.stdout, self.returncode, self.stderr = stdout, rc, ""


def _mock(monkeypatch, responses):
    """responses: dict tool -> dict result. status/get_screen_size handled too."""
    calls = []

    def fake_run(cmd, **k):
        calls.append(cmd)
        if cmd[:2] == [driver._bin(), "status"] or (len(cmd) > 1 and cmd[1] == "status"):
            return _Run("Cua Driver daemon is running")
        if "call" in cmd:
            tool = cmd[cmd.index("call") + 1]
            if tool == "get_screen_size":
                return _Run(json.dumps({"scale_factor": 2.0}))
            return _Run(json.dumps(responses.get(tool, {})))
        return _Run("")
    monkeypatch.setattr(driver.subprocess, "run", fake_run)
    monkeypatch.setattr(driver, "_bin", lambda: "/usr/local/bin/cua-driver")
    monkeypatch.setattr(driver, "available", lambda: True)
    driver._scale.cache_clear()
    return calls


def test_click_scales_points_to_pixels_and_uses_desktop_scope(monkeypatch):
    calls = _mock(monkeypatch, {"click": {"ok": True}})
    assert driver.click(100, 50) is True
    payload = json.loads([c for c in calls if "click" in c][-1][-1])
    assert payload["scope"] == "desktop"
    assert payload["x"] == 200 and payload["y"] == 100      # x2 retina scaling


def test_click_reports_failure_on_error(monkeypatch):
    _mock(monkeypatch, {"click": {"error": "no window"}})
    assert driver.click(10, 10) is False


def test_type_text_targets_frontmost_pid(monkeypatch):
    calls = _mock(monkeypatch, {"type_text": {"ok": True}})
    monkeypatch.setattr(driver, "_frontmost_pid", lambda: 4321)
    assert driver.type_text("hello") is True
    payload = json.loads([c for c in calls if "type_text" in c][-1][-1])
    assert payload["pid"] == 4321 and payload["text"] == "hello"


def test_disabled_via_config_is_a_clean_noop(monkeypatch):
    monkeypatch.setattr(driver.config, "load", lambda: {"use_cua_driver": False})
    assert driver.enabled() is False
    # click short-circuits without touching the daemon
    assert driver.click(1, 1) is False


def test_front_window_prefers_frontmost_pid(monkeypatch):
    _mock(monkeypatch, {"list_windows": {"windows": [
        {"app_name": "WindowManager", "is_on_screen": True, "pid": 1, "window_id": 9,
         "layer": 0, "z_index": 9999, "title": "App Icon Window"},
        {"app_name": "Cursor", "is_on_screen": True, "pid": 628, "window_id": 92,
         "layer": 0, "z_index": 1000, "title": "core.py"},
    ]}})
    monkeypatch.setattr(driver, "_frontmost_pid", lambda: 628)
    assert driver._front_window() == (628, 92, "Cursor")


def test_ax_snapshot_shapes_elements(monkeypatch):
    _mock(monkeypatch, {
        "list_windows": {"windows": [
            {"app_name": "Cursor", "is_on_screen": True, "pid": 628, "window_id": 92,
             "layer": 0, "z_index": 1000, "title": "core.py"}]},
        "get_window_state": {"elements": [
            {"element_index": 0, "role": "AXButton", "label": "Save"},
            {"element_index": 1, "role": "AXStaticText", "label": ""},   # dropped (no label)
            {"element_index": 2, "role": "AXLink", "label": "Docs"}]}})
    monkeypatch.setattr(driver, "_frontmost_pid", lambda: 628)
    snap = driver.ax_snapshot()
    assert snap["app"] == "Cursor" and snap["pid"] == 628 and snap["window_id"] == 92
    assert [e["label"] for e in snap["elements"]] == ["Save", "Docs"]


def test_click_element_matches_best_label(monkeypatch):
    calls = _mock(monkeypatch, {
        "list_windows": {"windows": [
            {"app_name": "Cursor", "is_on_screen": True, "pid": 628, "window_id": 92,
             "layer": 0, "z_index": 1000, "title": "x"}]},
        "get_window_state": {"elements": [
            {"element_index": 5, "role": "AXButton", "label": "System Settings…"},
            {"element_index": 6, "role": "AXCheckBox", "label": "Settings"}]},
        "click": {"ok": True}})
    monkeypatch.setattr(driver, "_frontmost_pid", lambda: 628)
    assert driver.click_element("system settings") is True
    payload = json.loads([c for c in calls if "call" in c and "click" == c[c.index("call") + 1]][-1][-1])
    assert payload["element_index"] == 5      # tighter match wins over bare "Settings"


def test_click_element_no_confident_match_returns_false(monkeypatch):
    _mock(monkeypatch, {
        "list_windows": {"windows": [
            {"app_name": "Cursor", "is_on_screen": True, "pid": 628, "window_id": 92,
             "layer": 0, "z_index": 1000, "title": "x"}]},
        "get_window_state": {"elements": [
            {"element_index": 6, "role": "AXCheckBox", "label": "Source"}]}})
    monkeypatch.setattr(driver, "_frontmost_pid", lambda: 628)
    assert driver.click_element("about this mac") is False     # falls back to vision


def test_click_at_clicks_exact_element(monkeypatch):
    calls = _mock(monkeypatch, {"click": {"ok": True}})
    assert driver.click_at(628, 92, 5) is True
    payload = json.loads([c for c in calls if "call" in c][-1][-1])
    assert payload == {"pid": 628, "window_id": 92, "element_index": 5}


def test_secret_typing_never_routes_through_cua_driver(monkeypatch):
    # pointer.type_value(sensitive=True) must NOT call cua-driver (argv leak)
    import core.pointer as pointer
    monkeypatch.setattr(driver, "type_text",
                        lambda t: (_ for _ in ()).throw(AssertionError("secret hit cua-driver argv")))
    monkeypatch.setattr(pointer, "_type_in_process", lambda text: True)
    assert pointer.type_value("ABCDE1234F", sensitive=True) is True
