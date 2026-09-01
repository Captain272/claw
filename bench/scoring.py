"""
Scoring.

Shape borrowed from ClawProBench (suyoumo/ClawProBench), which weights a REPEATABLE
pass far above a lucky one:

    FinalScore = 100 * S^0.40 * r_all^0.45 * r_any^0.15

    S      weighted mean scenario score over every trial   (quality)
    r_all  scenarios that passed in EVERY trial            (reliability — the big term)
    r_any  scenarios that passed in AT LEAST ONE trial     (upside)

That weighting is the right one for a voice assistant, where the actual failure mode
is not "cannot" but "sometimes". An agent that answers correctly two times in three is
not 67% of an agent — it is an agent you stop trusting.

The trial-count roots (r_all^(1/T), and 1-(1-r_any)^(1/T)) keep a 1-trial run on the
same scale as a 3-trial one, so a cheap run and an expensive one are comparable; with
T=1 both collapse to the plain pass rate, which is the honest reading.

SKIPPED scenarios (unmet `requires`) are excluded from every term and counted
separately. They are never scored zero — a benchmark that punishes you for not having
a screen attached is measuring the runner, not the agent.
"""


def scenario_score(check_results):
    """Weighted mean over APPLICABLE checks. None when nothing could be evaluated —
    the caller must report that as n/a, not as a zero."""
    live = [c for c in check_results if c["applicable"]]
    if not live:
        return None
    total_w = sum(c["weight"] for c in live) or 1.0
    return sum(c["score"] * c["weight"] for c in live) / total_w


def aggregate(rows, trials):
    """`rows`: one dict per (scenario, trial) with keys id, dimension, weight, score,
    passed, skipped. Returns the headline numbers plus a per-dimension breakdown."""
    by_id = {}
    for r in rows:
        by_id.setdefault(r["id"], []).append(r)

    scored, skipped = {}, {}
    for sid, rs in by_id.items():
        if all(r["skipped"] for r in rs):
            skipped[sid] = rs[0]
            continue
        scored[sid] = [r for r in rs if not r["skipped"]]

    if not scored:
        return {"final_score": 0.0, "S": 0.0, "r_all": 0.0, "r_any": 0.0, "trials": trials,
                "scenarios": 0, "skipped": len(skipped), "passed_all": 0, "passed_any": 0,
                "dimensions": {}, "note": "nothing runnable — every scenario was skipped"}

    tw = sum(rs[0]["weight"] for rs in scored.values()) or 1.0
    S = sum(rs[0]["weight"] * (sum(r["score"] or 0.0 for r in rs) / len(rs))
            for rs in scored.values()) / tw
    all_rate = sum(rs[0]["weight"] for rs in scored.values()
                   if all(r["passed"] for r in rs)) / tw
    any_rate = sum(rs[0]["weight"] for rs in scored.values()
                   if any(r["passed"] for r in rs)) / tw

    t = max(1, int(trials))
    r_all = all_rate ** (1.0 / t)
    r_any = 1.0 - (1.0 - any_rate) ** (1.0 / t)
    final = 100.0 * (S ** 0.40) * (r_all ** 0.45) * (r_any ** 0.15)

    dims = {}
    for sid, rs in scored.items():
        d = dims.setdefault(rs[0]["dimension"], {"n": 0, "passed_all": 0, "score": 0.0, "w": 0.0})
        d["n"] += 1
        d["w"] += rs[0]["weight"]
        d["score"] += rs[0]["weight"] * (sum(r["score"] or 0.0 for r in rs) / len(rs))
        d["passed_all"] += 1 if all(r["passed"] for r in rs) else 0
    for d in dims.values():
        d["score"] = round(d["score"] / (d["w"] or 1.0), 4)
        d.pop("w")

    return {
        "final_score": round(final, 2),
        "S": round(S, 4), "r_all": round(r_all, 4), "r_any": round(r_any, 4),
        "trials": t, "scenarios": len(scored), "skipped": len(skipped),
        "passed_all": sum(1 for rs in scored.values() if all(r["passed"] for r in rs)),
        "passed_any": sum(1 for rs in scored.values() if any(r["passed"] for r in rs)),
        "dimensions": dict(sorted(dims.items())),
    }
