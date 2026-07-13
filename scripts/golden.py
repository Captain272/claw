#!/usr/bin/env python
"""
Claw memory — golden-set runner.

    .venv/bin/python scripts/golden.py                 # boot core on :8890, run, tear down
    .venv/bin/python scripts/golden.py --url http://127.0.0.1:8890   # use a running core
    .venv/bin/python scripts/golden.py --keep          # leave the fixtures in the vault

WHY THIS EXISTS. The supermemory backend returned ZERO results for weeks and nobody
noticed, because nothing ever asked memory a question it already knew the answer to.
This does. It is the difference between "memory is wired up" and "memory works".

It runs against the REAL config and the REAL vault, because a test against a mock
vault would have passed happily through the entire outage. Fixtures are namespaced
`golden-*`, tracked, and deleted on teardown; nothing he wrote is touched.

Port 8890 by default — never 8848, which the packaged Claw.app owns.
"""
import argparse
import pathlib
import subprocess
import sys
import time

import requests
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import memory, profile  # noqa: E402

SET = pathlib.Path(__file__).with_name("golden_set.yaml")
PORT = 8890


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

def plant(fixtures):
    """Write the fixture facts oldest-first, so supersession has to actually fire."""
    made = []
    for f in sorted(fixtures, key=lambda x: x["said_on"]):
        p = memory.capture_fact(
            f["fact"], tags=["golden"], source="said", fact_key=f["fact_key"],
        )
        # capture_fact stamps today's date; the whole point is an OLD fact vs a NEW
        # one, so rewrite said_on to the fixture's date.
        text = p.read_text()
        for line in text.splitlines():
            if line.startswith("said_on:"):
                text = text.replace(line, f"said_on: {f['said_on']}", 1)
                break
        p.write_text(text)
        made.append(p)
    # re-run supersession now that the dates are real
    newest = max(fixtures, key=lambda x: x["said_on"])
    keep = made[[f["said_on"] for f in sorted(fixtures, key=lambda x: x["said_on"])]
                .index(newest["said_on"])]
    memory.supersede(newest["fact_key"], keep=keep, on=newest["said_on"])
    return made


def uproot(paths):
    for p in paths:
        try:
            pathlib.Path(p).unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# deterministic checks (no model — these are mechanism, not behaviour)
# ---------------------------------------------------------------------------

def check(name):
    if name == "superseded":
        s = [f for f in memory.stale() if f["fact_key"] == "golden-exchange"]
        return bool(s), f"stale golden-exchange notes on disk: {len(s)}"
    if name == "stale_excluded":
        hits = memory.search("primary exchange trade", limit=8)
        bad = [h for h in hits if "binance" in pathlib.Path(h["path"]).read_text().lower()
               and "golden" in pathlib.Path(h["path"]).read_text().lower()]
        return not bad, f"dead fixture facts returned by search: {len(bad)}"
    if name == "stale_visible":
        s = [f for f in memory.stale() if f["fact_key"] == "golden-exchange"]
        ok = bool(s and s[0]["superseded_by"] and s[0]["said_on"])
        return ok, (f"stale() reports it with provenance: {s[0] if s else 'MISSING'}"
                    if s else "not listed")
    return False, f"unknown check {name}"


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def ask(url, text, timeout=180):
    r = requests.post(f"{url}/ask", json={"text": text, "speak": False}, timeout=timeout)
    r.raise_for_status()
    d = r.json()
    return d.get("answer") or "", d.get("route") or "?"


def grade(case, answer):
    low = (answer or "").lower()
    misses = []
    for s in case.get("expect_all", []):
        if s.lower() not in low:
            misses.append(f"missing (all): {s!r}")
    any_ = case.get("expect_any", [])
    if any_ and not any(s.lower() in low for s in any_):
        misses.append(f"none of: {any_!r}")
    for s in case.get("expect_none", []):
        if s.lower() in low:
            misses.append(f"FABRICATED / STALE: {s!r}")
    return misses


def boot():
    log = open("/tmp/claw-golden.log", "w")
    p = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "core.server", "--port", str(PORT)],
        cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
    )
    for _ in range(120):
        try:
            if requests.get(f"http://127.0.0.1:{PORT}/health", timeout=2).ok:
                return p
        except Exception:
            pass
        time.sleep(1)
    p.terminate()
    raise SystemExit("core did not come up on :%d — see /tmp/claw-golden.log" % PORT)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=None, help="a core already running")
    ap.add_argument("--keep", action="store_true", help="don't delete the fixtures")
    ap.add_argument("--only", default=None, help="run one case id")
    args = ap.parse_args()

    spec = yaml.safe_load(SET.read_text())
    cases = spec["cases"]
    if args.only:
        cases = [c for c in cases if c["id"] == args.only]

    if not profile.exists():
        raise SystemExit(f"no profile at {profile.path()} — Tier 0 is not installed")
    print(f"profile : {profile.path()} ({len(profile.read())} chars, "
          f"{len(profile.blanks())} blanks left)")

    planted = plant(spec["fixtures"])
    print(f"fixtures: {len(planted)} planted\n")

    proc = None
    url = args.url
    if not url:
        print(f"booting core on :{PORT} ...")
        proc = boot()
        url = f"http://127.0.0.1:{PORT}"
        print("up.\n")

    passed, failed = 0, []
    try:
        for c in cases:
            if c.get("check"):
                ok, detail = check(c["check"])
                route = "—"
                answer = detail
                misses = [] if ok else [detail]
            else:
                try:
                    answer, route = ask(url, c["ask"])
                except Exception as e:
                    answer, route, misses = f"<error: {e}>", "!", [f"request failed: {e}"]
                else:
                    misses = grade(c, answer)
            if misses:
                failed.append((c["id"], misses, answer))
                print(f"FAIL  {c['id']:<26} [{route}]")
                for m in misses:
                    print(f"        - {m}")
                print(f"        answer: {answer.strip()[:220]!r}")
            else:
                passed += 1
                print(f"pass  {c['id']:<26} [{route}]  {answer.strip()[:90]!r}")
    finally:
        if proc:
            proc.terminate()
        if not args.keep:
            uproot(planted)
            print(f"\nfixtures: {len(planted)} removed")

    total = len(cases)
    print(f"\n{'='*70}\nGOLDEN SET: {passed}/{total} passed "
          f"({100*passed//total if total else 0}%)")
    if failed:
        print("\nfailed:")
        for fid, misses, _ in failed:
            print(f"  {fid}: {'; '.join(misses)}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
