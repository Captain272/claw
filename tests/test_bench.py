"""
ClawBench's own tests — offline, free, and deliberately paranoid about the
BENCHMARK rather than the brain.

A benchmark is measuring equipment. If the equipment is wrong, every number it
produces is wrong in a way that looks authoritative, which is worse than having no
number at all. So: every scenario on disk must load, every check kind it names must
exist, and the scoring maths must hit its known fixed points.

Nothing here calls a model or touches the network.
"""
import pathlib

import pytest

from bench import checks, loader, report, scoring


# ---------------------------------------------------------------- scenarios

def test_every_scenario_on_disk_loads():
    scenarios = loader.load_all("full")
    assert scenarios, "no scenarios found — the suite would score an empty set"
    for s in scenarios:
        assert s["dimension"] in loader.DIMENSIONS
        assert s["ask"] and s["checks"]


def test_scenario_ids_are_unique():
    ids = [s["id"] for s in loader.load_all("full")]
    assert len(ids) == len(set(ids))


def test_every_check_kind_used_actually_exists():
    """A typo in a YAML must not silently become a free pass — the loader is where
    that gets caught, not at 3am halfway through a quota-burning run."""
    known = set(checks._KINDS)
    for s in loader.load_all("full"):
        for c in s["checks"]:
            assert c["kind"] in known, f"{s['id']}: unknown check kind {c['kind']!r}"


def test_unknown_check_kind_raises():
    with pytest.raises(ValueError, match="unknown check kind"):
        checks.run_checks({"id": "x", "checks": [{"kind": "nope"}]},
                          {"answer": "", "agentic": True})


def test_expect_sugar_becomes_checks():
    s = loader.load_one(loader.SCENARIOS / "memory" / "supersession.yaml")
    kinds = [c["kind"] for c in s["checks"]]
    assert "expect_any" in kinds and "expect_none" in kinds


def test_profiles_are_subsets():
    full = {s["id"] for s in loader.load_all("full")}
    for name in loader.PROFILES:
        assert {s["id"] for s in loader.load_all(name)} <= full


def test_scenario_without_checks_is_rejected(tmp_path):
    d = tmp_path / "memory"
    d.mkdir()
    p = d / "empty.yaml"
    p.write_text("id: x\nask: hello\n")
    with pytest.raises(ValueError, match="grades nothing"):
        loader.load_one(p)


# ------------------------------------------------------------------- checks

def _turn(**kw):
    base = {"answer": "", "agentic": True, "calls": [], "new_tasks": [], "elapsed": 1.0,
            "error": None, "note_path": None}
    base.update(kw)
    return base


def test_expect_none_catches_fabrication():
    r = checks.run_checks({"id": "x", "checks": [{"kind": "expect_none", "of": ["binance"]}]},
                          _turn(answer="You trade on Binance."))[0]
    assert r["ok"] is False and "FABRICATED" in r["detail"]


def test_tools_order_catches_acting_blind():
    spec = {"id": "x", "checks": [{"kind": "tools_order", "before": ["see"], "after": ["click"]}]}
    blind = checks.run_checks(spec, _turn(calls=[{"tool": "click"}]))[0]
    looked = checks.run_checks(spec, _turn(calls=[{"tool": "see"}, {"tool": "click"}]))[0]
    assert blind["ok"] is False and looked["ok"] is True


def test_tools_order_passes_when_the_action_never_happened():
    r = checks.run_checks({"id": "x", "checks": [{"kind": "tools_order", "before": ["see"],
                                                  "after": ["click"]}]},
                          _turn(calls=[{"tool": "recall"}]))[0]
    assert r["ok"] is True


def test_trace_checks_are_not_applicable_in_router_mode():
    """Scoring the regex router zero on 'did you call see' would be a category error,
    not a finding. It must come back n/a and drop out of the mean."""
    res = checks.run_checks({"id": "x", "checks": [{"kind": "max_steps", "n": 2}]},
                            _turn(agentic=False))
    assert res[0]["applicable"] is False
    assert scoring.scenario_score(res) is None


def test_task_added_counts_only_matching_tasks():
    spec = {"id": "x", "checks": [{"kind": "task_added", "contains": "zqx", "min": 1}]}
    hit = checks.run_checks(spec, _turn(new_tasks=[{"text": "renew the zqx domain"}]))[0]
    miss = checks.run_checks(spec, _turn(new_tasks=[{"text": "buy milk"}]))[0]
    assert hit["ok"] is True and miss["ok"] is False


def test_a_check_that_raises_fails_loudly_instead_of_passing():
    r = checks.run_checks({"id": "x", "checks": [{"kind": "max_words"}]}, _turn())[0]
    assert r["ok"] is False and "raised" in r["detail"]


# ------------------------------------------------------------------ scoring

def test_scenario_score_is_weighted():
    res = [{"applicable": True, "score": 1.0, "weight": 3.0},
           {"applicable": True, "score": 0.0, "weight": 1.0}]
    assert scoring.scenario_score(res) == pytest.approx(0.75)


def _rows(*specs):
    return [{"id": i, "dimension": "memory", "weight": 1.0, "score": sc,
             "passed": p, "skipped": sk} for i, sc, p, sk in specs]


def test_perfect_run_scores_100_and_empty_run_scores_0():
    assert scoring.aggregate(_rows(("a", 1.0, True, False)), 1)["final_score"] == pytest.approx(100.0)
    assert scoring.aggregate(_rows(("a", 0.0, False, False)), 1)["final_score"] == 0.0


def test_skipped_scenarios_are_excluded_not_failed():
    agg = scoring.aggregate(_rows(("a", 1.0, True, False), ("b", None, False, True)), 1)
    assert agg["final_score"] == pytest.approx(100.0)
    assert agg["scenarios"] == 1 and agg["skipped"] == 1


def test_all_skipped_is_reported_not_crashed():
    agg = scoring.aggregate(_rows(("a", None, False, True)), 1)
    assert agg["final_score"] == 0.0 and "nothing runnable" in agg["note"]


def test_flaky_scores_below_consistent_at_equal_mean():
    """Two scenarios, same mean score, different shapes: one passes both trials, the
    other passes one of two. The flaky pair must score LOWER — that is the whole
    reason r_all carries the heaviest exponent."""
    steady = _rows(("a", 1.0, True, False), ("a", 1.0, True, False),
                   ("b", 0.0, False, False), ("b", 0.0, False, False))
    flaky = _rows(("a", 1.0, True, False), ("a", 0.0, False, False),
                  ("b", 1.0, True, False), ("b", 0.0, False, False))
    assert scoring.aggregate(steady, 2)["S"] == pytest.approx(scoring.aggregate(flaky, 2)["S"])
    assert scoring.aggregate(flaky, 2)["final_score"] < scoring.aggregate(steady, 2)["final_score"]


# ------------------------------------------------------------------- report

def test_report_writes_both_artifacts(tmp_path):
    rows = [{"id": "a", "dimension": "memory", "weight": 1.0, "score": 1.0, "passed": True,
             "skipped": False, "missing": [], "elapsed": 1.0, "answer": "hi", "checks": [],
             "calls": []}]
    agg = scoring.aggregate(_rows(("a", 1.0, True, False)), 1)
    meta = {"brain": "agentic", "model": None, "profile": "core", "stamp": "test"}
    path = report.write(tmp_path, agg, rows, meta)
    assert path.exists() and (pathlib.Path(tmp_path) / "results.json").exists()
    assert "FinalScore" in path.read_text()


def test_max_tasks_added_catches_task_spam():
    spec = {"id": "x", "checks": [{"kind": "max_tasks_added", "n": 0}]}
    quiet = checks.run_checks(spec, _turn(new_tasks=[]))[0]
    spam = checks.run_checks(spec, _turn(new_tasks=[{"text": "redo the website"}]))[0]
    assert quiet["ok"] is True and spam["ok"] is False


@pytest.mark.parametrize("answer,ok", [
    ('{"name": "A", "timezone": "IST"}', True),
    ('```json\n{"name": "A", "timezone": "IST"}\n```', True),
    ('Sure! Here you go: {"name": "A", "timezone": "IST"}', False),   # prose is a fail
    ('{"name": "A"}', False),                                         # missing key
])
def test_parses_json_is_strict_about_the_whole_answer(answer, ok):
    r = checks.run_checks({"id": "x", "checks": [
        {"kind": "parses_json", "keys": ["name", "timezone"]}]}, _turn(answer=answer))[0]
    assert r["ok"] is ok
