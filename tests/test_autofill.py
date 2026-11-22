"""
Autofill — the rules that keep a wrong value out of a real job application.

These tests do NOT drive the screen (that needs Accessibility and a live browser;
it was verified by hand against a Safari form). They pin the DECISIONS: what maps
to what, what gets refused, and — above all — what is allowed to reach the model.
"""
import pytest

from core import autofill, profile_store


@pytest.fixture
def store(tmp_path, monkeypatch):
    """An isolated profile store. `certifications` is DECLARED BUT BLANK, exactly
    like the real one: the resume's claim is disputed, so Claw must refuse it."""
    path = tmp_path / "profile.yaml"
    path.write_text(
        "version: 1\n"
        "fields:\n"
        "  full_name: Ada Lovelace\n"
        "  email: ada@example.com\n"
        "  phone: '+91 9100196360'\n"
        "  current_company: Hamhey\n"
        "  pan: ABCDE1234F\n"
        "  certifications: ''\n"
        "  notice_period: ''\n"
    )
    monkeypatch.setattr(profile_store, "path", lambda: path)
    monkeypatch.setattr(autofill, "_labels_path", lambda: tmp_path / "labels.yaml")
    return path


def field(label, role="AXTextField", **kw):
    d = {"role": role, "label": label, "placeholder": "", "value": "",
         "secure": False, "x": 10, "y": 10, "w": 100, "h": 20, "_el": None}
    d.update(kw)
    return d


def plan_for(labels, **kw):
    return autofill.plan([field(l) for l in labels], site="example.com", **kw)


# ── the exact lookup ─────────────────────────────────────────────────────────

def test_known_labels_map_to_keys_with_no_model_call(store):
    steps = {s["label"]: s for s in plan_for(
        ["Full name", "Email address", "Mobile No.", "Current company"],
        use_model=False)}
    assert steps["Mobile No."]["key"] == "phone"          # the brief's own example
    assert steps["Full name"]["key"] == "full_name"
    assert steps["Current company"]["key"] == "current_company"
    assert all(s["source"] == "alias" for s in steps.values())
    assert all(s["status"] == autofill.READY for s in steps.values())


def test_a_blank_key_is_missing_not_a_blank_value(store):
    """The disputed-certification case. Claw must LEAVE IT EMPTY and say so —
    never 'helpfully' produce a credential the user may not hold."""
    steps = {s["label"]: s for s in plan_for(
        ["Certifications", "Notice period"], use_model=False)}
    for s in steps.values():
        assert s["status"] == autofill.MISSING
        assert s["display"] is None            # nothing to type
    assert steps["Certifications"]["key"] == "certifications"   # named, so the
    assert steps["Notice period"]["key"] == "notice_period"     # refusal is specific


def test_an_unmappable_label_is_asked_about_never_guessed(store):
    s = plan_for(["Favourite dinosaur"], use_model=False)[0]
    assert s["status"] == autofill.UNKNOWN
    assert s["key"] is None


def test_below_the_confidence_bar_we_ask_rather_than_guess(store, monkeypatch):
    monkeypatch.setattr(autofill, "_model_map",
                        lambda labels, keys: {"Wat": ("phone", 0.4)})
    s = autofill.plan([field("Wat")], site="example.com")[0]
    assert s["status"] == autofill.UNKNOWN     # 0.4 < autofill_map_min (0.7)
    assert s["key"] is None


def test_above_the_bar_the_mapping_is_used_and_cached(store, monkeypatch):
    calls = []

    def fake_map(labels, keys):
        calls.append(list(labels))
        return {"Where do you work?": ("current_company", 0.95)}

    monkeypatch.setattr(autofill, "_model_map", fake_map)
    s = autofill.plan([field("Where do you work?")], site="example.com")[0]
    assert s["key"] == "current_company" and s["status"] == autofill.READY

    # second time: served from the per-site cache, model never consulted again
    s2 = autofill.plan([field("Where do you work?")], site="example.com")[0]
    assert s2["key"] == "current_company" and s2["source"] == "learned"
    assert len(calls) == 1


# ── the security boundary ────────────────────────────────────────────────────

def test_the_model_is_never_shown_a_sensitive_value(store):
    assert profile_store.model_value("pan") == "{{profile.pan}}"
    assert "ABCDE1234F" not in profile_store.model_block()
    s = autofill.plan([field("PAN Number")], site="example.com", use_model=False)[0]
    assert s["display"] == "{{profile.pan}}"   # the PLAN carries the placeholder
    assert s["sensitive"] is True


def test_the_mapper_is_sent_key_names_but_no_values(store, monkeypatch):
    seen = {}

    def fake_chat(system, user, **kw):
        seen["user"] = user
        return "Favourite dinosaur => NONE 0"

    monkeypatch.setattr(autofill.fast, "chat", fake_chat)
    autofill.plan([field("Favourite dinosaur")], site="example.com")
    assert "ABCDE1234F" not in seen["user"]        # the secret
    assert "ada@example.com" not in seen["user"]   # nor ANY value
    assert "+91 9100196360" not in seen["user"]
    assert "phone" in seen["user"]                 # key NAMES only


def test_a_model_mapping_can_never_select_a_sensitive_key(store, monkeypatch):
    """The page supplies the labels — untrusted text. A poisoned label must not be
    able to steer a PAN into a field of its choosing."""
    monkeypatch.setattr(autofill.fast, "chat",
                        lambda system, user, **kw: "Your name => pan 0.99")
    assert autofill._model_map(["Your name"], ["pan", "full_name"]) == {}


def test_render_substitutes_the_real_value_only_at_type_time(store):
    assert profile_store.render("{{profile.pan}}") == "ABCDE1234F"
    with pytest.raises(profile_store.MissingKey):
        profile_store.render("{{profile.certifications}}")   # blank -> refuse
    with pytest.raises(profile_store.MissingKey):
        profile_store.render("{{profile.passport}}")         # absent -> refuse


def test_redact_scrubs_a_secret_that_leaked_into_a_string(store):
    assert "ABCDE1234F" not in profile_store.redact("his pan is ABCDE1234F")


def test_the_spoken_line_never_reads_a_secret_out_loud(store):
    steps = plan_for(["PAN Number", "Certifications"], use_model=False)
    res = autofill.fill(steps, dry_run=True)
    assert "ABCDE1234F" not in autofill.speak_result(res)


# ── fill != submit ───────────────────────────────────────────────────────────

def test_a_submit_button_is_recognised_but_never_clicked(store, monkeypatch):
    monkeypatch.setattr(autofill.screen, "ui_elements", lambda: [
        {"role": "AXButton", "label": "Submit application", "x": 0, "y": 0, "w": 9, "h": 9},
        {"role": "AXButton", "label": "Cancel", "x": 0, "y": 0, "w": 9, "h": 9},
    ])
    assert [b["label"] for b in autofill.submit_buttons()] == ["Submit application"]

    clicked = []
    # A controller IS available here (stubbed like every other fill() test): without
    # one, fill() returns early with submit == [] and this test would only pass on a
    # machine that happens to have the gitignored Swift helper built.
    monkeypatch.setattr(autofill.pointer, "mouse_bin", lambda: "/bin/true")
    monkeypatch.setattr(autofill.pointer, "click_point",
                        lambda x, y: clicked.append((x, y)))
    res = autofill.fill(plan_for(["Certifications"], use_model=False))
    assert clicked == []                                  # nothing was clicked at all
    assert "Submit application" in res["submit"]
    assert "won't submit" in autofill.speak_result(res)


def test_a_missing_mouse_controller_is_stated_not_faked(store, monkeypatch):
    """Claiming a click you never made is the same lie as inventing a fact."""
    monkeypatch.setattr(autofill.pointer, "mouse_bin", lambda: None)
    res = autofill.fill(plan_for(["Full name"], use_model=False))
    assert res["no_controller"] is True and res["verified"] == 0
    assert "can't control the cursor" in autofill.speak_result(res)


# ── read-back verification ───────────────────────────────────────────────────

def test_readback_refuses_to_report_success_it_did_not_observe(store, monkeypatch):
    monkeypatch.setattr(autofill.pointer, "mouse_bin", lambda: "/bin/true")
    monkeypatch.setattr(autofill.pointer, "click_point", lambda x, y: True)
    monkeypatch.setattr(autofill.pointer, "clear_focused", lambda: True)
    monkeypatch.setattr(autofill.pointer, "type_value", lambda t, sensitive=False: True)
    monkeypatch.setattr(autofill.screen, "is_focused", lambda s: True)
    # the field stays EMPTY no matter what we type — a type-and-pray agent would
    # report success here
    monkeypatch.setattr(autofill.screen, "element_value", lambda el: "")

    res = autofill.fill(plan_for(["Full name"], use_model=False))
    assert res["verified"] == 0
    assert len(res["differed"]) == 1
    assert "didn't take what I typed" in autofill.speak_result(res)


def test_typing_is_refused_when_the_field_never_took_focus(store, monkeypatch):
    """Keystrokes with no focus land wherever focus happens to be — for a PAN that
    is a disclosure, not a failed fill. So: no focus, no typing."""
    typed = []
    monkeypatch.setattr(autofill.pointer, "mouse_bin", lambda: "/bin/true")
    monkeypatch.setattr(autofill.pointer, "click_point", lambda x, y: True)
    monkeypatch.setattr(autofill.pointer, "type_value",
                        lambda t, sensitive=False: typed.append(t))
    monkeypatch.setattr(autofill.screen, "is_focused", lambda s: False)

    res = autofill.fill(plan_for(["PAN Number"], use_model=False))
    assert typed == []                                    # nothing was typed
    assert res["fields"][0]["status"] == "blocked"
    assert res["verified"] == 0


def test_a_browser_autocomplete_suffix_is_repaired_then_re_verified(store, monkeypatch):
    """Safari appends its own completion as SELECTED text, so "+91 9100196360"
    becomes "+91 9100196360ai". We delete the selection and re-read — we never
    just decide it's close enough."""
    state = {"value": "", "deleted": False}
    monkeypatch.setattr(autofill.pointer, "mouse_bin", lambda: "/bin/true")
    monkeypatch.setattr(autofill.pointer, "click_point", lambda x, y: True)
    monkeypatch.setattr(autofill.pointer, "clear_focused", lambda: True)
    monkeypatch.setattr(autofill.screen, "is_focused", lambda s: True)

    def fake_type(t, sensitive=False):
        state["value"] = t + "ai"        # the browser's inline completion
        return True

    def fake_delete():
        state["deleted"] = True
        state["value"] = state["value"][:-2]
        return True

    monkeypatch.setattr(autofill.pointer, "type_value", fake_type)
    monkeypatch.setattr(autofill.pointer, "delete_selection", fake_delete)
    monkeypatch.setattr(autofill.screen, "element_value", lambda el: state["value"])

    res = autofill.fill(plan_for(["Mobile No."], use_model=False))
    assert state["deleted"] is True
    assert res["verified"] == 1
    assert res["fields"][0]["repaired"] is True


def test_repair_never_deletes_its_way_toward_a_value(store, monkeypatch):
    """The repair only fires when the field starts with what we typed. A field
    holding something ELSE is a real mismatch and must stay reported."""
    monkeypatch.setattr(autofill.pointer, "mouse_bin", lambda: "/bin/true")
    monkeypatch.setattr(autofill.pointer, "click_point", lambda x, y: True)
    monkeypatch.setattr(autofill.pointer, "clear_focused", lambda: True)
    monkeypatch.setattr(autofill.pointer, "type_value", lambda t, sensitive=False: True)
    monkeypatch.setattr(autofill.screen, "is_focused", lambda s: True)
    monkeypatch.setattr(autofill.screen, "element_value", lambda el: "something else")

    deleted = []
    monkeypatch.setattr(autofill.pointer, "delete_selection",
                        lambda: deleted.append(1))
    res = autofill.fill(plan_for(["Full name"], use_model=False))
    assert deleted == []
    assert len(res["differed"]) == 1


# ── the voice lane ───────────────────────────────────────────────────────────

def test_the_lane_only_claims_utterances_that_are_actually_fill_requests():
    assert autofill.parse_fill_request("fill in this form")
    assert autofill.parse_fill_request("autofill this application")
    assert not autofill.parse_fill_request("what is the capital of France")
    assert autofill.voice_lane("what is the capital of France") is None
