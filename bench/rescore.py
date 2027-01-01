"""
Re-grade a finished run against the CURRENT scenario definitions — free, offline.

    .venv/bin/python -m bench.rescore bench/results/20260830-015830-router

WHY. Half the failures in a first run are the benchmark's fault, not the brain's: an
`expect_any` list that wanted "are you sure" and got "You sure?" is measuring a
phrasing, not a behaviour. Fixing that must not cost another 18 paid turns, or the
honest fix loses to the cheap one and the suite slowly rots into a list of gotchas.

Every answer and tool trace is already in results.json, so a scenario fix can be
replayed against them exactly.

WHAT IT CANNOT REPLAY: side-effect checks (`task_added`, `note_written`, and
`max_tasks_added`) read state that existed during the run. Runs recorded before those
fields were stored keep their ORIGINAL result for those checks and are marked
`replayed: False` — carried over, not re-derived. Nothing is silently re-invented.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from bench import checks, loader, report, scoring    # noqa: E402

SIDE_EFFECT = {"task_added", "note_written", "max_tasks_added"}


def rescore(run_dir):
    run_dir = pathlib.Path(run_dir)
    data = json.loads((run_dir / "results.json").read_text())
    current = {s["id"]: s for s in loader.load_all("full")}
    rows, carried, dropped = [], 0, []

    for row in data["rows"]:
        if row["skipped"]:
            rows.append(row)
            continue
        s = current.get(row["id"])
        if s is None:                      # scenario deleted since the run
            dropped.append(row["id"])
            continue
        turn = {"answer": row.get("answer") or "", "agentic": row.get("agentic"),
                "calls": row.get("calls") or [], "new_tasks": row.get("new_tasks"),
                "elapsed": row.get("elapsed") or 0.0, "error": row.get("error"),
                "note_path": row.get("note_path"), "sim": row.get("sim")}
        replayable = turn["new_tasks"] is not None
        old_by_kind = {}
        for c in row.get("checks") or []:
            old_by_kind.setdefault(c["kind"], []).append(c)

        fresh = []
        for spec, res in zip(s["checks"], checks.run_checks(s, turn)):
            if spec["kind"] in SIDE_EFFECT and not replayable:
                prev = (old_by_kind.get(spec["kind"]) or [None]).pop(0)
                if prev:
                    fresh.append({**prev, "replayed": False})
                    carried += 1
                    continue
            fresh.append({**res, "replayed": True})

        score = scoring.scenario_score(fresh)
        rows.append({**row, "score": score, "checks": fresh,
                     "passed": score is not None and score >= s["pass_threshold"]})

    agg = scoring.aggregate(rows, data["summary"]["trials"])
    meta = {**data["meta"], "rescored_from": str(run_dir)}
    out = run_dir.parent / (run_dir.name + "-rescored")
    print(report.summary(agg, meta))
    if carried:
        print(f"\n  note: {carried} side-effect check(s) carried over from the original "
              f"run — not replayable offline")
    if dropped:
        print(f"  note: {len(dropped)} scenario(s) no longer exist and were excluded: "
              f"{', '.join(dropped)}")
    print(f"\n  was {data['summary']['final_score']:.2f}  ->  now {agg['final_score']:.2f} "
          f"({agg['final_score'] - data['summary']['final_score']:+.2f})")
    path = report.write(out, agg, rows, meta)
    print(f"\nreport: {path}")
    return agg


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m bench.rescore <run-dir>")
    rescore(sys.argv[1])
    return 0


if __name__ == "__main__":
    sys.exit(main())
