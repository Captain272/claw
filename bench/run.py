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


def run_suite(url, scenarios, trials, brain, caps, keep, no_reset=False, rows=None):
    """Seed once, run every trial, tear down whatever we created. The teardown is in
    a finally: a Ctrl-C halfway through a run must not leave bench fixtures in the
    user's real vault."""
    planted, created, journal, off_brain = [], set(), [], 0
    rows = [] if rows is None else rows      # the caller's list: an interrupted run
                                             # still has every row that finished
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
        seen = set()
        for s in live:
            seeded = runner.seed(s, seen)
            planted += seeded["facts"]
            journal += seeded["daily"]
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
                if s.get("screen") is not None:
                    problem = runner.sim_load(url, s["screen"])
                    if problem:
                        raise SystemExit(
                            f"\nABORTED at {s['id']}: the core would not load the simulated "
                            f"screen ({problem}). Without it the agent acts on the real one.")
                turn = runner.ask(url, s["ask"], s["timeout_seconds"], save=s["save"])
                if s.get("screen") is not None:
                    turn["sim"] = runner.sim_state(url)
                    runner.sim_load(url, None)
                infra = runner.infra_failure(turn)
                if infra:             # the finally below still removes the fixtures
                    raise SystemExit(
                        f"\nABORTED at {s['id']}: the model never answered ({infra!r}).\n"
                        f"  answer: {turn['answer'][:160]!r}\n"
                        "  This is the login or the quota, not the brain. Nothing was "
                        "scored. Run `claude` and `/login`, then re-run.")
                # A turn the FALLBACK router answered is not a measurement of the agentic
                # brain. One is a finding; three in a row is a brain that is not running.
                off_brain = off_brain + 1 if (brain == "agentic" and
                                              turn["route"] not in (None, "agentic")) else 0
                if off_brain >= 3:
                    raise SystemExit(
                        f"\nABORTED at {s['id']}: three turns in a row were answered by "
                        f"the router ({turn['route']!r}), not the agentic brain. See core.log.")
                tr = runner.trace(url)
                turn["calls"] = tr.get("calls") or []
                turn["stop"] = tr.get("stop")          # how the agent turn ended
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
                       "sim": turn.get("sim"),           # simulated screen end state
                       "stop": turn.get("stop"),
                       "checks": results}
                rows.append(row)
                print(report.line(row))
                # Remove this scenario's tasks NOW, not at the end. tasks.add() dedupes,
                # so a task left behind made the same ask in trial 2 — or a paraphrase of
                # it later in trial 1 — create nothing, and a correct agent scored 0.
                if not keep and turn["new_tasks"]:
                    runner.unseed([], {t["id"] for t in turn["new_tasks"]})
    finally:
        if keep:
            print(f"\n{report.YELLOW}--keep: {len(planted)} fixture fact(s) and "
                  f"{len(created)} created task(s) LEFT IN THE VAULT{report.OFF}")
        else:
            runner.unseed(planted, created, journal)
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
        proc = runner.boot(cfg, log_path=run_dir / "core.log", core_bin=args.core_bin)
        url = f"http://127.0.0.1:{runner.PORT}"
        print("up.\n")
    rows, stopped = [], None
    try:
        run_suite(url, scenarios, args.trials, brain, caps, args.keep, args.no_reset, rows)
    except (KeyboardInterrupt, SystemExit) as e:
        stopped = e                 # keep what finished: 40 paid turns are not disposable
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except Exception:
                proc.kill()
    agg = scoring.aggregate(rows, args.trials)
    from core import config as _config
    meta = {"brain": brain,
            "model": args.model or (str(_config.get("agentic_model")) if brain == "agentic"
                                    else str(_config.get("cli_model"))),
            "profile": args.profile, "stamp": stamp,
            "url": url, "scenarios": [s["id"] for s in scenarios],
            "interrupted": bool(stopped),
            "core": "packaged" if args.core_bin else ("external" if args.url else "source")}
    if stopped is not None:
        if rows:
            report.write(run_dir, agg, rows, meta)
            print(f"\n{report.YELLOW}stopped early — {len(rows)} finished turn(s) saved to "
                  f"{run_dir}{report.OFF}")
        if isinstance(stopped, SystemExit):
            raise stopped
        raise SystemExit(130)
    print(report.summary(agg, meta))
    path = report.write(run_dir, agg, rows, meta)
    print(f"\nreport: {path}")
    return agg


def main():
    ap = argparse.ArgumentParser(prog="bench.run", description="ClawBench")
    ap.add_argument("--profile", default="core", choices=sorted(loader.PROFILES))
    ap.add_argument("--dimension", action="append", choices=list(loader.DIMENSIONS))
    ap.add_argument("--only", action="append", help="run just these scenario ids")
    ap.add_argument("--skip", action="append", default=[],
                    help="leave these scenario ids out (e.g. one that drives a real app, "
                         "before repeating it --trials times)")
    ap.add_argument("--trials", type=int, default=1, help="repeats per scenario (quota!)")
    ap.add_argument("--brain", default="agentic", choices=["agentic", "router"])
    ap.add_argument("--model", default=None, help="override agentic_model for this run")
    ap.add_argument("--compare", action="store_true", help="run router AND agentic, print the delta")
    ap.add_argument("--url", default=None, help="grade a core that is already running")
    ap.add_argument("--core-bin", default=None,
                    help="boot this PACKAGED core binary (Claw.app/Contents/Resources/"
                         "core-dist/claw-core/claw-core) instead of the source tree")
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

    scenarios = [s for s in loader.load_all(args.profile, args.dimension, args.only)
                 if s["id"] not in set(args.skip)]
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
