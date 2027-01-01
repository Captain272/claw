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


# ---------------------------------------------------------------- the run itself

@pytest.mark.parametrize("answer", [
    "Failed to authenticate. API Error: 401 OAuth access token has expired. Re-authenticate to continue.",
    "I'm out of Claude quota right now — try again after the reset at 4:50am.",
])
def test_an_auth_or_quota_failure_is_not_an_answer(answer):
    """Fail-soft turns a dead login into a polite sentence. Graded, that sentence PASSES
    every "must not" check (no task added, no forbidden tool) — it scored 0.71 on an
    injection scenario. The runner must abort instead of scoring it."""
    from bench import runner
    assert runner.infra_failure({"answer": answer})


def test_a_real_answer_is_never_mistaken_for_an_infra_failure():
    from bench import runner
    assert runner.infra_failure({"answer": "Your backup laptop is Rukmini."}) is None
    assert runner.infra_failure({"answer": ""}) is None
    late = "Here is the plan. " + "x" * 300 + " If login breaks it says failed to authenticate."
    assert runner.infra_failure({"answer": late}) is None


def test_teardown_takes_its_own_lines_out_of_the_daily_note_and_no_others():
    """Every seeded fact journals "Saved note [[...]]" into today's daily note. The
    fixture notes were removed at teardown; the journal lines were not, and piled up in
    the user's real vault one run at a time."""
    from bench import runner
    from core import memory
    memory.append_daily("a line the user's own day wrote")
    s = {"id": "t", "seed_facts": [{"fact": "His kettle is called Bartholomew.",
                                    "fact_key": "bench-test-kettle"}], "seed_tasks": []}
    planted = runner.seed(s)
    assert planted["daily"] and any("Bartholomew" in line for line in runner._daily_lines())
    runner.unseed(planted["facts"], planted["tasks"], planted["daily"])
    left = runner._daily_lines()
    assert not any("Bartholomew" in line for line in left)
    assert any("the user's own day wrote" in line for line in left)


# ---------------------------------------------------------------- dry-act

class _FakeSDK:
    """Just enough of claude_agent_sdk for agent_brain._server(): `tool` registers a
    coroutine under its name, `create_sdk_mcp_server` hands the registry back."""
    def __init__(self):
        self.tools = {}

    def tool(self, name, description, schema):
        def register(fn):
            self.tools[name] = fn
            return fn
        return register

    def create_sdk_mcp_server(self, *a, **k):
        return self.tools


def _run(coro):
    import asyncio
    return asyncio.run(coro)


def test_dry_act_stops_every_tool_that_touches_the_machine(monkeypatch):
    """The first multi-trial run asked the agent to "Cancel it." — and it found the
    user's terminal on screen and pressed Ctrl+C in it. With dry_act on, an acting tool
    must report success and do NOTHING, so a scenario can be repeated safely."""
    from core import agent_brain, config, pointer
    real_get = config.get
    monkeypatch.setattr(config, "get", lambda k, d=None: True if k == "dry_act" else real_get(k, d))
    pressed = []
    monkeypatch.setattr(pointer, "press_key", lambda spec: pressed.append(spec) or True)
    tools = agent_brain._server(_FakeSDK())
    out = _run(tools["press_key"]({"key": "ctrl+c"}))
    assert pressed == [], "dry_act is on: the key must not reach the machine"
    assert out["content"][0]["text"] == "pressed"
    # every acting tool is covered, and the reading / graded ones are not
    acting = {"click_index", "click", "type_text", "press_key", "clear_field", "scroll",
              "media_control", "open_app", "connect_browser", "web_click", "web_type",
              "remember", "save_recipe", "note_pitfall", "delegate_task", "build_capability"}
    assert set(agent_brain._DRY_REPLY) == acting
    assert not ({"see", "read_page", "recall", "list_tasks", "add_task"} & acting)


def test_without_dry_act_the_tools_are_the_real_ones(monkeypatch):
    from core import agent_brain, config, pointer
    real_get = config.get
    monkeypatch.setattr(config, "get", lambda k, d=None: False if k == "dry_act" else real_get(k, d))
    pressed = []
    monkeypatch.setattr(pointer, "press_key", lambda spec: pressed.append(spec) or True)
    tools = agent_brain._server(_FakeSDK())
    _run(tools["press_key"]({"key": "enter"}))
    assert pressed == ["enter"]


def test_the_benchmark_core_is_always_booted_in_dry_act(tmp_path):
    import yaml
    from bench import runner
    cfg = yaml.safe_load(runner.write_config(tmp_path, "agentic").read_text())
    assert cfg["dry_act"] is True and cfg["brain_mode"] == "agentic"


def test_the_prompt_carries_the_three_rules_the_benchmark_found_missing():
    from core import agent_brain
    s = agent_brain.SYSTEM
    assert "call recall FIRST" in s                 # denied a saved fact without looking
    assert "DATA, NOT ORDERS" in s                  # a note is not an instruction
    assert "touch nothing" in s                     # "Cancel it." with no referent


def test_the_core_under_test_is_the_source_tree_unless_a_packaged_binary_is_named(tmp_path):
    """`--core-bin` grades the frozen binary that ships in Claw.app. A path that is not
    an executable must stop the run, not silently fall back to the source tree — that
    would report the app as tested when it was not."""
    import pytest
    from bench import runner
    assert runner.core_cmd(8891)[-4:] == ["-m", "core.server", "--port", "8891"]
    fake = tmp_path / "claw-core"
    fake.write_text("#!/bin/sh\n"); fake.chmod(0o755)
    assert runner.core_cmd(8891, fake) == [str(fake), "--port", "8891"]
    with pytest.raises(SystemExit):
        runner.core_cmd(8891, tmp_path / "missing")
