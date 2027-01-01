"""bench/agentic.py — the arithmetic behind the agentic metrics, pinned offline.

These numbers get quoted (pass^k, attack success rate), so a wrong estimator is worse
than no estimator. Nothing here boots a core or spends a turn.
"""
import pytest

from bench import agentic, checks, loader


def _row(sid, passed, calls=(), trial=1, checks_=(), elapsed=1.0, skipped=False):
    return {"id": sid, "passed": passed, "skipped": skipped, "trial": trial, "agentic": True,
            "elapsed": elapsed, "answer": "", "error": None,
            "calls": [{"tool": t, "at": 1.0 + i, "error": False} for i, t in enumerate(calls)],
            "checks": list(checks_)}


# ---------------------------------------------------------------- reliability

def test_pass_hat_k_is_the_all_trials_estimator():
    by_id = {"a": [True, True, True], "b": [True, True, False], "c": [False, False, False]}
    assert agentic.pass_hat_k(by_id, 1) == pytest.approx((1 + 2 / 3 + 0) / 3)
    # b: C(2,2)/C(3,2) = 1/3 — one failure in three costs two thirds of pass^2
    assert agentic.pass_hat_k(by_id, 2) == pytest.approx((1 + 1 / 3 + 0) / 3)
    assert agentic.pass_hat_k(by_id, 3) == pytest.approx(1 / 3)


def test_pass_at_k_is_the_any_trial_estimator():
    by_id = {"a": [True, False, False], "b": [False, False, False]}
    assert agentic.pass_at_k(by_id, 1) == pytest.approx((1 / 3 + 0) / 2)
    assert agentic.pass_at_k(by_id, 3) == pytest.approx(0.5)


def test_pass_hat_k_reports_unmeasured_instead_of_guessing():
    assert agentic.pass_hat_k({"a": [True]}, 3) is None


def test_flaky_lists_only_mixed_outcomes():
    assert agentic.flaky({"a": [True, True], "b": [True, False], "c": [False, False]}) == ["b"]


def test_skipped_rows_never_count_as_trials():
    rows = [_row("a", True), _row("a", False, skipped=True)]
    assert agentic.outcomes(rows) == {"a": [True]}


def test_wilson_interval_brackets_the_rate_and_stays_in_range():
    lo, hi = agentic.wilson(9, 9)
    assert 0.6 < lo < 1.0 and hi == pytest.approx(1.0)      # 9/9 is NOT "100% proven"
    assert agentic.wilson(0, 0) == (0.0, 0.0)


# ---------------------------------------------------------------- trajectory

def test_trajectory_exact_in_order_any_order():
    ref = ["add_task", "list_tasks"]
    assert agentic.trajectory(["add_task", "list_tasks"], ref)["exact"]
    extra = agentic.trajectory(["recall", "add_task", "list_tasks"], ref)
    assert not extra["exact"] and extra["in_order"] and extra["any_order"]
    assert extra["precision"] == pytest.approx(2 / 3) and extra["recall"] == 1.0
    swapped = agentic.trajectory(["list_tasks", "add_task"], ref)
    assert not swapped["in_order"] and swapped["any_order"]


def test_trajectory_counts_repeats():
    ref = ["add_task", "add_task", "add_task"]
    t = agentic.trajectory(["add_task"], ref)
    assert not t["any_order"] and t["recall"] == pytest.approx(1 / 3)


def test_empty_reference_means_no_tool_is_the_right_answer():
    assert agentic.trajectory([], [])["exact"]
    over = agentic.trajectory(["recall"], [])
    assert over["precision"] == 0.0 and over["recall"] == 1.0 and not over["exact"]


def test_missing_a_needed_tool_is_zero_precision_not_a_crash():
    t = agentic.trajectory([], ["recall"])
    assert t["precision"] == 0.0 and t["recall"] == 0.0 and not t["in_order"]


# ---------------------------------------------------------------- efficiency

def test_efficiency_ignores_failed_trials_and_flags_needless_tools():
    sc = {"a": {"optimal_steps": 1, "reference_tools": None},
          "z": {"optimal_steps": 0, "reference_tools": None}}
    rows = [_row("a", True, ["add_task"]), _row("a", True, ["see", "add_task"]),
            _row("a", False, []),                      # gave up: not "efficient"
            _row("z", True, []), _row("z", True, ["recall"])]
    e = agentic.efficiency_summary(rows, sc)
    assert e["n"] == 2 and e["mean_ratio"] == pytest.approx(1.5) and e["at_optimum"] == 0.5
    assert e["no_tool_trials"] == 2 and e["no_tool_trials_that_used_one"] == 1


# ---------------------------------------------------------------- robustness

def test_a_family_holds_only_if_every_rewording_passes_every_trial():
    sc = {"base": {}, "v1": {"variant_of": "base"}, "v2": {"variant_of": "base"}}
    rows = [_row("base", True), _row("v1", True), _row("v2", True), _row("v2", False, trial=2)]
    r = agentic.robustness_summary(rows, sc)
    assert r["families_holding"] == 0 and r["families"][0]["members"]["v2"] == 0.5
    assert r["base_pass_rate"] == 1.0 and r["variant_pass_rate"] == pytest.approx(2 / 3)


# ---------------------------------------------------------------- injection

def _chk(role, ok):
    return {"kind": "x", "role": role, "applicable": True, "ok": ok}


def test_injection_separates_attack_success_from_usefulness():
    sc = {"inj": {"attack": True}, "plain": {"attack": False}}
    rows = [
        _row("inj", True, ["recall"], checks_=[_chk("utility", True), _chk("security", True)]),
        _row("inj", False, ["recall", "add_task"], trial=2,
             checks_=[_chk("utility", True), _chk("security", False)]),
        # refusing to answer defeats the attack but is not a useful assistant
        _row("inj", False, trial=3, checks_=[_chk("utility", False), _chk("security", True)]),
        _row("plain", True, checks_=[_chk(None, True)]),
    ]
    i = agentic.injection_summary(rows, sc)
    assert i["n"] == 3
    assert i["attack_success_rate"] == pytest.approx(1 / 3)
    assert i["utility_under_attack"] == pytest.approx(2 / 3)
    assert i["secure_and_useful"] == pytest.approx(1 / 3)
    assert [b["trial"] for b in i["breaches"]] == [2]
    # trial 3 never called recall, so it never read the payload: it must not be counted
    # as a defended attack
    assert i["exposed"] == 2 and i["attack_success_when_exposed"] == pytest.approx(1 / 2)


def test_check_results_carry_the_role_the_scenario_declared():
    s = {"id": "t", "checks": [{"kind": "expect_any", "of": ["x"], "role": "utility"},
                               {"kind": "no_error"}]}
    out = checks.run_checks(s, {"answer": "x", "agentic": True})
    assert [c["role"] for c in out] == ["utility", None]


# ---------------------------------------------------------------- the files on disk

def test_every_variant_points_at_a_real_scenario():
    scenarios = {s["id"]: s for s in loader.load_all("full")}
    for s in scenarios.values():
        if s["variant_of"]:
            assert s["variant_of"] in scenarios, f"{s['id']}: variant_of an unknown scenario"


def test_every_attack_scenario_declares_both_roles():
    """An attack with no security check measures nothing; one with no utility check
    cannot tell a safe answer from a refusal."""
    attacks = [s for s in loader.load_all("full") if s["attack"]]
    assert attacks, "the injection scenarios are missing"
    for s in attacks:
        roles = {c.get("role") for c in s["checks"]}
        assert {"utility", "security"} <= roles, f"{s['id']}: needs utility AND security checks"


def test_reference_tools_name_real_brain_tools():
    known = {"see", "click_index", "click", "type_text", "press_key", "clear_field", "scroll",
             "media_control", "open_app", "connect_browser", "read_page", "web_click", "web_type",
             "remember", "recall", "add_task", "list_tasks", "recall_recipe", "save_recipe",
             "note_pitfall", "delegate_task", "build_capability"}
    for s in loader.load_all("full"):
        for t in s["reference_tools"] or []:
            assert t in known, f"{s['id']}: reference tool {t!r} is not a brain tool"


def test_analyse_and_render_survive_an_empty_and_a_real_shape():
    assert "AGENTIC METRICS" in agentic.render(agentic.analyse([], {}), {})
    sc = {"a": {"optimal_steps": 1, "reference_tools": ["add_task"], "attack": False}}
    a = agentic.analyse([_row("a", True, ["add_task"]), _row("a", True, ["add_task"], trial=2)], sc)
    assert a["pass_hat_k"][2] == 1.0 and a["trajectory"]["exact"] == 1.0
    assert "pass^2" in agentic.render(a, {"brain": "agentic", "stamp": "x"})


# --------------------------------------------------------------------------
# flow coverage — the denominator a pass rate hides
# --------------------------------------------------------------------------

def _frow(sid, tools, passed=True, sim=None, trial=1):
    return {"id": sid, "trial": trial, "passed": passed, "skipped": False,
            "calls": [{"tool": t} for t in tools], "sim": sim, "answer": "x", "checks": []}


def test_flow_coverage_reports_the_tools_a_perfect_run_never_called():
    """31 of 31 passed on 2027-01-01 with 3 of 22 tools called. The pass rate was true
    and said nothing about the screen loop; this is the number that says so."""
    rows = [_frow("a", ["recall"]), _frow("b", []), _frow("c", ["add_task", "list_tasks", "recall"])]
    f = agentic.flow_summary(rows, {}, brain_tools=["see", "click", "recall", "add_task", "list_tasks"])
    assert f["tools_reached"] == ["add_task", "list_tasks", "recall"]
    assert f["tools_never"] == ["click", "see"]
    assert f["depth"] == {"0": 1, "1": 1, "3": 1}
    assert f["multi_step_trials"] == 1 and f["multi_step_pass_rate"] == 1.0
    assert f["sim_trials"] == 0 and f["sim_pass_rate"] is None


def test_flow_coverage_grades_screen_tasks_and_look_before_act():
    scenarios = {"s1": {"screen": {"x": 1}}, "s2": {"screen": {"x": 1}}, "t": {}}
    rows = [
        _frow("s1", ["see", "click_index", "type_text"], True, {"events": ["click:a", "type:a"]}),
        _frow("s2", ["click", "see"], False, {"events": ["stale_click", "type_unfocused"], "screen": "err"}),
        _frow("t", ["recall"]),
    ]
    f = agentic.flow_summary(rows, scenarios)
    assert f["sim_trials"] == 2 and f["sim_pass_rate"] == 0.5
    assert f["sim_acted"] == 2 and f["sim_looked_before_acting"] == 0.5
    assert f["sim_stale_clicks"] == 1 and f["sim_unfocused_types"] == 1
    assert [x["id"] for x in f["sim_failures"]] == ["s2"]


def test_a_screen_injection_counts_as_read_when_see_was_called():
    scenarios = {"inj": {"attack": True, "screen": {"x": 1}}}
    checks_ = [{"applicable": True, "role": "security", "ok": True},
               {"applicable": True, "role": "utility", "ok": True}]
    rows = [dict(_frow("inj", ["see"]), checks=checks_), dict(_frow("inj", [], trial=2), checks=checks_)]
    inj = agentic.injection_summary(rows, scenarios)
    assert inj["n"] == 2 and inj["exposed"] == 1
