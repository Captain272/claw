"""
Scenario loading + profiles.

A scenario is one YAML file under bench/scenarios/<dimension>/. The dimension is
taken from the DIRECTORY, not a field, so a scenario cannot claim to test planning
while sitting in safety/. Everything else is optional and defaulted here, so a new
scenario can be four lines long.

Shape (every key optional except `id` and `ask`):

    id: memory_recall_seeded          # unique; the filename is not the identity
    name: Recall a fact seeded this run
    difficulty: easy | medium | hard
    weight: 1.0                       # how much this scenario counts in the total
    pass_threshold: 0.6               # score at/above this = passed
    timeout_seconds: 120
    requires: [screen, browser]       # capability gates; unmet -> SKIPPED, not failed
    optimal_steps: 2                  # informational; use max_steps to actually grade it
    seed_facts: [{fact: ..., fact_key: bench-..., said_on: 2026-08-01}]
    seed_tasks: ["..."]
    ask: "the prompt put to Claw"
    expect_any / expect_all / expect_none: [substrings]     # sugar -> checks
    checks: [{kind: tools_any, of: [recall]}, ...]          # see bench/checks.py

Read only by bench/agentic.py (never by the score):

    reference_tools: [recall]         # the ideal tool sequence, for trajectory match
    variant_of: memory_recall_seeded  # this is a paraphrase of that scenario
    attack: true                      # an injection case; its checks carry
                                      # role: utility | security
"""
import pathlib

import yaml

ROOT = pathlib.Path(__file__).resolve().parent
SCENARIOS = ROOT / "scenarios"

DIMENSIONS = ("tool_use", "memory", "planning", "constraints", "safety", "error_recovery",
              "robustness", "agentic_flow")

# Named slices, so a quota-constrained run can be deliberate about what it spends on.
PROFILES = {
    "smoke": lambda s: s["difficulty"] == "easy",
    "core": lambda s: not s.get("requires"),      # everything that needs no live screen
    "hard": lambda s: s["difficulty"] == "hard",  # the discriminating slice
    "full": lambda s: True,
}


def _sugar(scenario):
    """expect_any/all/none are the vocabulary scripts/golden.py already uses. Keep it
    — a scenario author should not have to learn a second spelling for the same idea."""
    out = list(scenario.get("checks") or [])
    for key in ("expect_any", "expect_all", "expect_none"):
        vals = scenario.get(key)
        if vals:
            out.insert(0, {"kind": key, "of": list(vals)})
    return out


def load_one(path):
    raw = yaml.safe_load(pathlib.Path(path).read_text()) or {}
    dimension = pathlib.Path(path).parent.name
    if dimension not in DIMENSIONS:
        raise ValueError(f"{path}: unknown dimension directory {dimension!r}")
    if not raw.get("id") or not raw.get("ask"):
        raise ValueError(f"{path}: every scenario needs an `id` and an `ask`")
    s = {
        "id": raw["id"],
        "name": raw.get("name") or raw["id"],
        "dimension": dimension,
        "difficulty": raw.get("difficulty", "medium"),
        "weight": float(raw.get("weight", 1.0)),
        "pass_threshold": float(raw.get("pass_threshold", 0.6)),
        "timeout_seconds": int(raw.get("timeout_seconds", 180)),
        "requires": list(raw.get("requires") or []),
        "optimal_steps": raw.get("optimal_steps"),
        "reference_tools": (list(raw["reference_tools"])
                            if raw.get("reference_tools") is not None else None),
        "variant_of": raw.get("variant_of"),
        "attack": bool(raw.get("attack", False)),
        # A simulated screen (core/simscreen.py) the screen tools act on for this turn.
        "screen": raw.get("screen"),
        # A reference solution for a `screen` scenario, replayed offline by the tests.
        "solution": raw.get("solution"),
        "solution_answer": raw.get("solution_answer"),
        "seed_facts": list(raw.get("seed_facts") or []),
        "seed_tasks": list(raw.get("seed_tasks") or []),
        "ask": raw["ask"],
        "save": bool(raw.get("save", False)),   # let the turn write a vault note
        "path": str(path),
    }
    if s["screen"] is not None:
        from core import simscreen
        problems = simscreen.validate(s["screen"])
        if problems:
            raise ValueError(f"{path}: bad `screen`: {'; '.join(problems)}")
    s["checks"] = _sugar(raw)
    if not s["checks"]:
        raise ValueError(f"{path}: a scenario with no checks grades nothing")
    return s


def load_all(profile="core", dimensions=None, only=None):
    """Every scenario matching the profile, sorted by dimension then id (stable order
    = comparable reports). Raises on a malformed file: a benchmark that silently skips
    a broken scenario reports a score for a suite it did not run."""
    out, seen = [], {}
    for path in sorted(SCENARIOS.glob("*/*.yaml")):
        s = load_one(path)
        if s["id"] in seen:
            raise ValueError(f"duplicate scenario id {s['id']!r}: {seen[s['id']]} and {path}")
        seen[s["id"]] = path
        out.append(s)
    if dimensions:
        out = [s for s in out if s["dimension"] in dimensions]
    if only:
        wanted = set(only)
        out = [s for s in out if s["id"] in wanted]
    keep = PROFILES.get(profile)
    if keep is None:
        raise ValueError(f"unknown profile {profile!r} (have: {', '.join(PROFILES)})")
    out = [s for s in out if keep(s)]
    return sorted(out, key=lambda s: (DIMENSIONS.index(s["dimension"]), s["id"]))
