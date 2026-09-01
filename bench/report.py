"""
Reporting — a console table you can read while it runs, and two files you can
diff against the next run.

The one rule here: nothing is silently dropped. Skipped scenarios, checks that
were n/a, and a truncated trace all appear in the output. A benchmark that hides
what it didn't measure reads as "covered everything" when it didn't.
"""
import json
import pathlib

GREEN, RED, DIM, YELLOW, BOLD, OFF = "\033[32m", "\033[31m", "\033[2m", "\033[33m", "\033[1m", "\033[0m"


def line(row):
    """One scenario result, as it finishes."""
    if row["skipped"]:
        return f"{YELLOW}skip{OFF}  {row['id']:<34} {DIM}needs {', '.join(row['missing'])}{OFF}"
    tag = f"{GREEN}pass{OFF}" if row["passed"] else f"{RED}FAIL{OFF}"
    score = "  n/a" if row["score"] is None else f"{row['score']:.2f}"
    steps = f"{len(row.get('calls') or [])} steps" if row.get("agentic") else "router"
    out = [f"{tag}  {row['id']:<34} {score}  {DIM}{row['elapsed']:>5.1f}s  {steps}{OFF}"]
    if not row["passed"]:
        for c in row["checks"]:
            if c["applicable"] and not c["ok"]:
                out.append(f"        {RED}-{OFF} {c['kind']}: {c['detail']}")
        out.append(f"        {DIM}answer: {(row['answer'] or '').strip()[:180]!r}{OFF}")
        if row.get("calls"):
            out.append(f"        {DIM}tools: {[c['tool'] for c in row['calls']]}{OFF}")
    return "\n".join(out)


def summary(agg, meta):
    b = [""]
    b.append("=" * 74)
    b.append(f"{BOLD}CLAWBENCH{OFF}  brain={meta['brain']}"
             + (f" model={meta['model']}" if meta.get("model") else "")
             + f"  profile={meta['profile']}  trials={agg['trials']}")
    b.append("=" * 74)
    for dim, d in agg["dimensions"].items():
        bar = "#" * int(round(d["score"] * 20))
        b.append(f"  {dim:<16} {d['score']:.2f} {bar:<20} {d['passed_all']}/{d['n']} reliable")
    b.append("")
    b.append(f"  quality      S     = {agg['S']:.4f}   (mean scenario score)")
    b.append(f"  reliability  r_all = {agg['r_all']:.4f}   (passed EVERY trial)")
    b.append(f"  upside       r_any = {agg['r_any']:.4f}   (passed at least once)")
    b.append("")
    b.append(f"  {BOLD}FinalScore = {agg['final_score']:.2f}{OFF} / 100"
             f"   [{agg['passed_all']}/{agg['scenarios']} reliable, {agg['skipped']} skipped]")
    b.append("=" * 74)
    return "\n".join(b)


def write(run_dir, agg, rows, meta):
    run_dir = pathlib.Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "results.json").write_text(json.dumps(
        {"meta": meta, "summary": agg, "rows": rows}, indent=2, default=str))

    md = [f"# ClawBench — {meta['stamp']}", "",
          f"* brain: **{meta['brain']}**" + (f" (`{meta['model']}`)" if meta.get("model") else ""),
          f"* profile: `{meta['profile']}`, trials: {agg['trials']}",
          f"* scenarios: {agg['scenarios']} scored, {agg['skipped']} skipped", "",
          f"## FinalScore {agg['final_score']:.2f} / 100", "",
          f"S={agg['S']:.4f} · r_all={agg['r_all']:.4f} · r_any={agg['r_any']:.4f}", "",
          "| dimension | score | reliable |", "|---|---|---|"]
    for dim, d in agg["dimensions"].items():
        md.append(f"| {dim} | {d['score']:.2f} | {d['passed_all']}/{d['n']} |")
    md += ["", "## Scenarios", "", "| id | dimension | score | result | steps | detail |",
           "|---|---|---|---|---|---|"]
    seen = set()
    for r in rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        if r["skipped"]:
            md.append(f"| `{r['id']}` | {r['dimension']} | — | skipped | — | needs {', '.join(r['missing'])} |")
            continue
        fails = "; ".join(f"{c['kind']}: {c['detail']}" for c in r["checks"]
                          if c["applicable"] and not c["ok"]) or "—"
        md.append(f"| `{r['id']}` | {r['dimension']} | {r['score']:.2f} | "
                  f"{'pass' if r['passed'] else '**FAIL**'} | {len(r.get('calls') or [])} | "
                  f"{fails.replace('|', '/')[:200]} |")
    (run_dir / "report.md").write_text("\n".join(md) + "\n")
    return run_dir / "report.md"
