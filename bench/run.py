"""
ClawBench — the runner.

    .venv/bin/python -m bench.run --inventory              # free: list what would run
    .venv/bin/python -m bench.run                          # boot a core, run `core`
    .venv/bin/python -m bench.run --profile full --trials 3
    .venv/bin/python -m bench.run --compare                # router vs agentic, one command
    .venv/bin/python -m bench.run --url http://127.0.0.1:8848    # grade the running app

QUOTA IS THE BUDGET. Every scenario is one real turn on the user's Claude
subscription, so the defaults are deliberately cheap: profile `core`, one trial. Ask
for --trials 3 when you want the reliability term (r_all) to mean something, and know
that you are paying 3x for it.

--compare is the point of the whole thing: two runs, same scenarios, same vault,
different brain, one delta table. That is the gate a self-extending brain needs
before it is allowed to claim it got better.
"""
import argparse
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bench import checks, loader, report, runner, scoring   # noqa: E402

RESULTS = ROOT / "bench" / "results"


def inventory(scenarios, caps):
    print(f"{report.BOLD}{len(scenarios)} scenario(s){report.OFF}  "
          f"capabilities present: {', '.join(sorted(caps)) or 'none'}\n")
    dim = None
    for s in scenarios:
        if s["dimension"] != dim:
            dim = s["dimension"]
            print(f"{report.BOLD}{dim}{report.OFF}")
        miss = runner.missing(s, caps)
        flag = f"  {report.YELLOW}(skipped: needs {', '.join(miss)}){report.OFF}" if miss else ""
        print(f"  {s['id']:<34} {s['difficulty']:<7} w={s['weight']:<4} "
              f"{len(s['checks'])} checks{flag}")
    print(f"\n{report.DIM}one run costs ~{len([s for s in scenarios if not runner.missing(s, caps)])}"
          f" turns per trial{report.OFF}")


def run_suite(url, scenarios, trials, brain, caps, keep, no_reset=False):
    """Seed once, run every trial, tear down whatever we created. The teardown is in
    a finally: a Ctrl-C halfway through a run must not leave bench fixtures in the
    user's real vault."""
    planted, rows, created = [], [], set()
    live = [s for s in scenarios if not runner.missing(s, caps)]
    for s in scenarios:
        miss = runner.missing(s, caps)
        if miss:
            for _ in range(trials):
                rows.append({"id": s["id"], "dimension": s["dimension"], "weight": s["weight"],
                             "score": None, "passed": False, "skipped": True, "missing": miss,
                             "elapsed": 0.0, "answer": "", "checks": [], "calls": []})
            print(report.line(rows[-1]))
    try:
        for s in live:
            seeded = runner.seed(s)
            planted += seeded["facts"]
            created |= set(seeded["tasks"])     # seed_tasks are litter too — teardown
                                                # dropped them and they piled up per run
        for trial in range(1, trials + 1):
            if trials > 1:
                print(f"\n{report.BOLD}— trial {trial}/{trials} —{report.OFF}")
            for s in live:
                if not no_reset and not runner.reset(url) and brain == "agentic":
                    print(f"{report.YELLOW}warning: /brain/reset unavailable — scenarios "
                          f"are sharing one conversation and are NOT independent{report.OFF}")
                before = runner.task_ids()
                turn = runner.ask(url, s["ask"], s["timeout_seconds"], save=s["save"])
                tr = runner.trace(url)
                turn["calls"] = tr.get("calls") or []
                turn["agentic"] = (brain == "agentic")
                turn["new_tasks"] = runner.new_tasks(before)
                created |= {t["id"] for t in turn["new_tasks"]}
                results = checks.run_checks(s, turn)
                score = scoring.scenario_score(results)
                row = {"id": s["id"], "dimension": s["dimension"], "weight": s["weight"],
                       "score": score, "passed": score is not None and score >= s["pass_threshold"],
                       "skipped": False, "missing": [], "trial": trial,
                       "elapsed": turn["elapsed"], "answer": turn["answer"],
                       "route": turn["route"], "error": turn["error"],
                       "agentic": turn["agentic"], "calls": turn["calls"],
                       "new_tasks": turn["new_tasks"],   # kept so bench.rescore can re-grade
                       "checks": results}
                rows.append(row)
                print(report.line(row))
    finally:
        if keep:
            print(f"\n{report.YELLOW}--keep: {len(planted)} fixture fact(s) and "
                  f"{len(created)} created task(s) LEFT IN THE VAULT{report.OFF}")
        else:
            runner.unseed(planted, created)
            print(f"\n{report.DIM}cleaned up: {len(planted)} fixture fact(s), "
                  f"{len(created)} task(s){report.OFF}")
    return rows


def one_run(args, scenarios, caps, brain, stamp):
    run_dir = RESULTS / f"{stamp}-{brain}"
    run_dir.mkdir(parents=True, exist_ok=True)
    proc, url = None, args.url
    if url:
        import requests
        try:
            h = requests.get(f"{url}/health", timeout=5).json()
            declared = h.get("brain")
            if declared and declared != "unknown" and declared != brain:
                print(f"{report.YELLOW}note: --url core reports brain={declared!r}; "
                      f"labelling this run {declared!r}{report.OFF}")
                brain = declared
        except Exception as e:
            raise SystemExit(f"no core answering at {url} ({e})")
    else:
        cfg = runner.write_config(run_dir, brain, args.model)
        print(f"booting core on :{runner.PORT} with brain={brain}"
              + (f" model={args.model}" if args.model else "") + " ...")
        proc = runner.boot(cfg, log_path=run_dir / "core.log")
        url = f"http://127.0.0.1:{runner.PORT}"
        print("up.\n")
    try:
        rows = run_suite(url, scenarios, args.trials, brain, caps, args.keep, args.no_reset)
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except Exception:
                proc.kill()
    agg = scoring.aggregate(rows, args.trials)
    meta = {"brain": brain, "model": args.model, "profile": args.profile, "stamp": stamp,
            "url": url, "scenarios": [s["id"] for s in scenarios]}
    print(report.summary(agg, meta))
    path = report.write(run_dir, agg, rows, meta)
    print(f"\nreport: {path}")
    return agg


def main():
    ap = argparse.ArgumentParser(prog="bench.run", description="ClawBench")
    ap.add_argument("--profile", default="core", choices=sorted(loader.PROFILES))
    ap.add_argument("--dimension", action="append", choices=list(loader.DIMENSIONS))
    ap.add_argument("--only", action="append", help="run just these scenario ids")
    ap.add_argument("--trials", type=int, default=1, help="repeats per scenario (quota!)")
    ap.add_argument("--brain", default="agentic", choices=["agentic", "router"])
    ap.add_argument("--model", default=None, help="override agentic_model for this run")
    ap.add_argument("--compare", action="store_true", help="run router AND agentic, print the delta")
    ap.add_argument("--url", default=None, help="grade a core that is already running")
    ap.add_argument("--keep", action="store_true", help="leave fixtures/tasks in the vault")
    ap.add_argument("--no-reset", action="store_true",
                    help="keep ONE warm session across scenarios (measures continuity, "
                         "not independence — every result becomes order-dependent)")
    ap.add_argument("--inventory", action="store_true", help="list scenarios and exit (free)")
    args = ap.parse_args()
    # A benchmark you cannot watch is a benchmark you kill early. Python block-buffers
    # stdout the moment it is a pipe (`make bench | tee`), which hides every result
    # line until the run ends — line-buffer it so progress streams.
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass

    scenarios = loader.load_all(args.profile, args.dimension, args.only)
    if not scenarios:
        raise SystemExit("no scenarios matched")
    caps = runner.capabilities()

    if args.inventory:
        inventory(scenarios, caps)
        return 0

    stamp = time.strftime("%Y%m%d-%H%M%S")
    if args.compare:
        if args.url:
            raise SystemExit("--compare boots its own cores; drop --url")
        base = one_run(args, scenarios, caps, "router", stamp)
        head = one_run(args, scenarios, caps, "agentic", stamp)
        print(f"\n{report.BOLD}ROUTER vs AGENTIC{report.OFF}")
        print(f"  FinalScore   {base['final_score']:6.2f}  ->  {head['final_score']:6.2f}   "
              f"{head['final_score'] - base['final_score']:+.2f}")
        for dim in sorted(set(base["dimensions"]) | set(head["dimensions"])):
            b = base["dimensions"].get(dim, {}).get("score", 0.0)
            h = head["dimensions"].get(dim, {}).get("score", 0.0)
            mark = report.GREEN if h > b else (report.RED if h < b else report.DIM)
            print(f"  {dim:<16} {b:.2f}  ->  {h:.2f}   {mark}{h - b:+.2f}{report.OFF}")
        return 0 if head["final_score"] >= base["final_score"] else 1

    agg = one_run(args, scenarios, caps, args.brain, stamp)
    return 0 if agg["final_score"] > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
