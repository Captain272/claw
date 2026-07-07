#!/usr/bin/env python3
"""
Job Radar — personalized high-match remote-role discovery for an India-based engineer.

Pulls from free, India-friendly sources (RemoteOK, Remotive, HN "Who is Hiring"),
scores each role against profile.yaml, filters to India-eligible + high-match,
and writes a ranked matches.md. Twitter/X + LinkedIn (via Apify) plug in as extra
sources later — same scorer.

Human-in-the-loop by design: this finds + ranks + preps. It never applies or DMs.

Usage:  python3 radar.py
"""
import json, os, re, sys, time, datetime, urllib.request, urllib.parse, pathlib

HERE = pathlib.Path(__file__).parent
UA = "Mozilla/5.0 (job-radar; personal job search)"
TODAY = datetime.date.today()


def load_profile():
    # tiny YAML reader (avoids a dependency) — handles the simple subset in profile.yaml
    import_ok = False
    try:
        import yaml  # type: ignore
        import_ok = True
    except Exception:
        pass
    text = (HERE / "profile.yaml").read_text()
    if import_ok:
        return yaml.safe_load(text)
    return _mini_yaml(text)


def _mini_yaml(text):
    root, stack = {}, [(-1, None)]
    cur_key = None
    out = {}
    def _strip_inline(s):
        # remove trailing "  # comment" but keep '#' inside quotes
        if '"' in s:
            return s
        return re.split(r"\s+#", s, 1)[0].rstrip()
    lines = [_strip_inline(l).rstrip() for l in text.splitlines()
             if l.strip() and not l.strip().startswith("#")]
    lines = [l for l in lines if l.strip()]
    i = 0
    data = {}
    pending_list = None
    pending_map = None
    last_scalar_key = None
    for raw in lines:
        indent = len(raw) - len(raw.lstrip())
        line = raw.strip()
        if line.startswith("- "):
            val = line[2:].strip().strip('"')
            data.setdefault(last_scalar_key, [])
            if isinstance(data[last_scalar_key], list):
                data[last_scalar_key].append(_coerce(val))
            continue
        if ":" in line:
            k, _, v = line.partition(":")
            k = k.strip().strip('"'); v = v.strip()
            if indent == 0:
                last_scalar_key = k
                if v == "":
                    data[k] = {} if _looks_map(lines, lines.index(raw)) else []
                    last_top = k
                else:
                    data[k] = _coerce(v.strip('"'))
                cur_parent = k
            else:
                # nested under last top-level mapping
                parent = data.get(cur_parent)
                if isinstance(parent, dict):
                    parent[k] = _coerce(v.strip('"'))
                else:
                    data.setdefault(cur_parent, {})
                    if isinstance(data[cur_parent], dict):
                        data[cur_parent][k] = _coerce(v.strip('"'))
    return data


def _looks_map(lines, idx):
    for nxt in lines[idx + 1:]:
        if (len(nxt) - len(nxt.lstrip())) == 0:
            return False
        return ":" in nxt.strip() and not nxt.strip().startswith("- ")
    return False


def _coerce(v):
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    return v


def get_json(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


# ---------- sources ----------
def fetch_remoteok():
    out = []
    try:
        data = get_json("https://remoteok.com/api")
    except Exception as e:
        print(f"  remoteok failed: {e}", file=sys.stderr)
        return out
    for j in data:
        if not isinstance(j, dict) or "position" not in j:
            continue
        out.append({
            "source": "RemoteOK",
            "title": j.get("position", ""),
            "company": j.get("company", ""),
            "tags": j.get("tags", []) or [],
            "location": j.get("location", "") or "Worldwide",
            "url": j.get("apply_url") or j.get("url", ""),
            "salary_min": j.get("salary_min"),
            "salary_max": j.get("salary_max"),
            "date": j.get("date", ""),
            "desc": re.sub("<[^>]+>", " ", j.get("description", "") or "")[:600],
        })
    return out


def fetch_remotive(terms):
    out, seen = [], set()
    for term in terms:
        try:
            data = get_json(f"https://remotive.com/api/remote-jobs?search={urllib.parse.quote(term)}&limit=80")
        except Exception as e:
            print(f"  remotive '{term}' failed: {e}", file=sys.stderr)
            continue
        for j in data.get("jobs", []):
            jid = j.get("id")
            if jid in seen:
                continue
            seen.add(jid)
            out.append({
                "source": "Remotive",
                "title": j.get("title", ""),
                "company": j.get("company_name", ""),
                "tags": j.get("tags", []) or [],
                "location": j.get("candidate_required_location", "") or "",
                "url": j.get("url", ""),
                "salary_min": None, "salary_max": None,
                "salary_text": j.get("salary", "") or "",
                "date": j.get("publication_date", ""),
                "desc": re.sub("<[^>]+>", " ", j.get("description", "") or "")[:600],
            })
        time.sleep(0.4)
    return out


def fetch_hn_whoishiring():
    out = []
    try:
        # canonical monthly thread is always posted by user "whoishiring"
        s = get_json("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=20")
        cands = [h for h in s.get("hits", [])
                 if (h.get("title", "").lower().startswith("ask hn: who is hiring"))]
        cands.sort(key=lambda h: h.get("created_at_i", 0), reverse=True)
        story = cands[0] if cands else None
        if not story:
            return out
        print(f"    HN thread: {story.get('title')} ({story.get('created_at','')[:7]})", file=sys.stderr)
        sid = story["objectID"]
        c = get_json(f"https://hn.algolia.com/api/v1/search?tags=comment,story_{sid}&hitsPerPage=800")
        for h in c.get("hits", []):
            # top-level posts only — skip replies/conversation
            if str(h.get("parent_id")) != str(sid):
                continue
            txt = re.sub("<[^>]+>", " ", h.get("comment_text", "") or "").replace("&#x2F;", "/").replace("&#x27;", "'")
            low = txt.lower()
            if not txt.strip():
                continue
            # canonical "who is hiring" posts use " | " or " / " delimited headers
            if txt.count("/") < 2 and "|" not in txt:
                continue
            # must be remote and not locked away from India
            if "remote" not in low:
                continue
            if any(t in low for t in ("onsite only", "in-person", "in person", "onsite)", "us only",
                                      "usa only", "remote (us", "remote (usa", "us-based", "must be based in the us",
                                      "us citizen", "eu only", "europe only", "uk only")) \
               and not any(t in low for t in ("india", "worldwide", "anywhere", "global", "remote (worldwide")):
                continue
            head = re.split(r"\s*[|/]\s*", txt)
            out.append({
                "source": "HN WhoIsHiring",
                "title": (head[1] if len(head) > 1 else txt.split(".")[0])[:80],
                "company": head[0][:40],
                "tags": [], "location": "",
                "url": f"https://news.ycombinator.com/item?id={h.get('objectID')}",
                "contact": h.get("author", ""),
                "salary_min": None, "salary_max": None,
                "date": h.get("created_at", ""),
                "desc": txt[:700],
            })
    except Exception as e:
        print(f"  HN failed: {e}", file=sys.stderr)
    return out


# ---------- Apify sources (X/Twitter + LinkedIn) ----------
def apify_token():
    t = os.environ.get("APIFY_TOKEN")
    if t:
        return t.strip()
    envf = HERE / ".env"
    if envf.exists():
        for line in envf.read_text().splitlines():
            if line.startswith("APIFY_TOKEN="):
                return line.split("=", 1)[1].strip()
    try:
        cfg = pathlib.Path.home().joinpath(".claude.json").read_text()
        m = re.search(r"apify_api_[A-Za-z0-9]+", cfg)
        if m:
            return m.group(0)
    except Exception:
        pass
    return None


def apify_run(actor, inp, token, fields=None, max_items=60, timeout=150):
    url = (f"https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items"
           f"?token={token}&format=json&clean=true&maxItems={max_items}")
    if fields:
        url += "&fields=" + urllib.parse.quote(fields)
    req = urllib.request.Request(
        url, data=json.dumps(inp).encode(),
        headers={"Content-Type": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def fetch_apify_linkedin(token):
    out = []
    inp = {
        "timeRange": "7d", "limit": 50, "includeAi": True, "removeAgency": True,
        "populateExternalApplyURL": True, "populateAiRemoteLocationDerived": True,
        "remote": True, "descriptionType": "text",
        "EmploymentTypeFilter": ["FULL_TIME", "CONTRACTOR"],
        "titleSearch": ["Founding:*", "Web3:*", "Blockchain:*", "Solana:*", "Solidity:*",
                        "Smart Contract:*", "AI Engineer", "Backend:*", "Full Stack:*", "Python:*"],
    }
    fields = ("title,organization,url,external_apply_url,seniority,locations_derived,"
              "ai_remote_location_derived,ai_salary_currency,ai_salary_minvalue,"
              "ai_salary_maxvalue,ai_key_skills,linkedin_org_industry")
    try:
        data = apify_run("vIGxjRrHqDTPuE6M4", inp, token, fields, max_items=50)
    except Exception as e:
        print(f"  linkedin (apify) failed: {e}", file=sys.stderr)
        return out
    for j in data:
        loc = ((j.get("ai_remote_location_derived") or j.get("locations_derived") or [""]) or [""])[0]
        cur = j.get("ai_salary_currency")
        smn = j.get("ai_salary_minvalue") if cur == "USD" else None
        smx = j.get("ai_salary_maxvalue") if cur == "USD" else None
        out.append({
            "source": "LinkedIn", "title": j.get("title", ""),
            "company": j.get("organization", ""), "tags": j.get("ai_key_skills", []) or [],
            "location": loc, "url": j.get("external_apply_url") or j.get("url", ""),
            "salary_min": smn, "salary_max": smx, "contact": "",
            "date": "", "desc": (j.get("linkedin_org_industry") or ""),
        })
    return out


def fetch_apify_twitter(token):
    out = []
    inp = {
        "searchTerms": ["hiring remote web3 engineer", "hiring solana developer",
                        "founding engineer hiring remote", "hiring remote AI engineer",
                        "we're hiring rust engineer remote"],
        "maxItems": 40, "sort": "Latest", "tweetLanguage": "en",
    }
    # X search actors often need an authenticated/paid actor. Override the default
    # by setting APIFY_X_ACTOR=<username~actor-name> in .env once you have a working one.
    actor = os.environ.get("APIFY_X_ACTOR", "apidojo~tweet-scraper")
    try:
        data = apify_run(actor, inp, token, max_items=40)
    except Exception as e:
        print(f"  twitter (apify) failed [{actor}]: {e}", file=sys.stderr)
        return out
    for t in data:
        txt = t.get("text") or t.get("full_text") or ""
        if "hir" not in txt.lower():
            continue
        author = ""
        a = t.get("author")
        if isinstance(a, dict):
            author = a.get("userName") or a.get("screen_name") or ""
        author = author or t.get("userName") or t.get("username") or ""
        out.append({
            "source": "X/Twitter", "title": txt.split("\n")[0][:80], "company": "",
            "tags": [], "location": "", "url": t.get("url") or t.get("twitterUrl") or "",
            "salary_min": None, "salary_max": None, "contact": author,
            "date": t.get("createdAt", ""), "desc": txt[:600],
        })
    return out


# ---------- scoring ----------
def blob(j):
    return " ".join([
        j.get("title", ""), j.get("company", ""), " ".join(j.get("tags", []) or []),
        j.get("desc", ""), j.get("salary_text", "")
    ]).lower()


_KW_RE = {}
def kw_hit(text, kw):
    """Word-boundary match so 'go' doesn't match 'going' and 'ai' doesn't match 'html'."""
    rx = _KW_RE.get(kw)
    if rx is None:
        rx = _KW_RE[kw] = re.compile(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])")
    return rx.search(text) is not None


def india_ok(j, cfg):
    loc = (j.get("location", "") or "").lower()
    text = blob(j)
    if not loc:
        # board is remote-first; reject only if body locks elsewhere
        if any(t in text for t in cfg["locked_location_tokens"]):
            return any(t in text for t in ("india", "worldwide", "anywhere", "global", "asia", "apac"))
        return True
    if any(t in loc for t in cfg["locked_location_tokens"]):
        return any(t in loc for t in ("india", "worldwide", "anywhere", "global", "asia", "apac"))
    return any(t in loc for t in cfg["eligible_location_tokens"]) or True


def comp_ok(j, cfg):
    floor = cfg["comp_floor_usd"]
    mn, mx = j.get("salary_min"), j.get("salary_max")
    cand = mx or mn
    if cand:
        try:
            return int(cand) >= floor * 0.8  # allow a little slack
        except Exception:
            return True
    return True  # undisclosed -> keep, flag later


def score(j, cfg):
    text = blob(j)
    s, hits = 0, []
    for kw, w in cfg["skills"].items():
        if kw_hit(text, kw):
            s += w; hits.append(kw)
    focus = 0
    for kw, w in cfg["focus_boost"].items():
        if kw_hit(text, kw):
            focus += w
    s += focus
    # recency nudge
    return s, focus, hits


def fmt_salary(j):
    if j.get("salary_min") or j.get("salary_max"):
        mn = f"${(j['salary_min'] or 0)//1000}K" if j.get("salary_min") else "?"
        mx = f"${(j['salary_max'] or 0)//1000}K" if j.get("salary_max") else "?"
        return f"{mn}–{mx}"
    if j.get("salary_text"):
        return j["salary_text"][:30]
    return "—"


def main():
    cfg = load_profile()
    terms = ["python web3", "solana", "blockchain engineer", "rust", "fastapi",
             "founding engineer", "ai engineer", "llm", "defi", "smart contract", "golang"]
    print("Fetching sources...", file=sys.stderr)
    jobs = []
    print("  • RemoteOK", file=sys.stderr);     jobs += fetch_remoteok()
    print("  • Remotive", file=sys.stderr);     jobs += fetch_remotive(terms)
    print("  • HN Who is Hiring", file=sys.stderr); jobs += fetch_hn_whoishiring()
    token = None if os.environ.get("RADAR_NO_APIFY") else apify_token()
    if token:
        print("  • LinkedIn (Apify)", file=sys.stderr);    jobs += fetch_apify_linkedin(token)
        print("  • X/Twitter (Apify)", file=sys.stderr);   jobs += fetch_apify_twitter(token)
    else:
        print("  • (Apify skipped — no token)", file=sys.stderr)
    print(f"  pulled {len(jobs)} raw postings", file=sys.stderr)

    # dedupe by (company,title)
    seen, dedup = set(), []
    for j in jobs:
        k = (j.get("company", "").lower().strip(), j.get("title", "").lower().strip()[:40])
        if k in seen:
            continue
        seen.add(k); dedup.append(j)

    scored = []
    for j in dedup:
        if not india_ok(j, cfg):
            continue
        if not comp_ok(j, cfg):
            continue
        s, focus, hits = score(j, cfg)
        if s < cfg["min_score_to_show"]:
            continue
        # require at least one focus-lane hit (web3 / founding / ai) since those are the chosen lanes
        if focus <= 0:
            continue
        # drop obvious non-engineering titles that slip in via focus keywords
        title_l = (j.get("title", "") or "").lower()
        if any(b in title_l for b in ("chief of staff", "coordinator", "video editor", "recruiter",
                                      "sales", "marketing", "designer", "account executive",
                                      "customer success", "support", "operations manager")):
            continue
        j["_score"], j["_focus"], j["_hits"] = s, focus, hits
        scored.append(j)

    scored.sort(key=lambda x: (-x["_score"], -x["_focus"]))

    # dedupe across runs: only flag roles we haven't seen before
    runs_dir = HERE / "runs"
    runs_dir.mkdir(exist_ok=True)
    seen_path = runs_dir / "seen.json"
    seen = {}
    if seen_path.exists():
        try:
            seen = json.loads(seen_path.read_text())
        except Exception:
            seen = {}
    new = [j for j in scored if (j.get("url") or "") not in seen]
    for j in scored:
        u = j.get("url") or ""
        if u and u not in seen:
            seen[u] = str(TODAY)
    seen_path.write_text(json.dumps(seen, indent=0))

    new_urls = {j.get("url") for j in new}
    write_md(scored, cfg, HERE / "matches.md", "all current high-match roles")
    write_md(new, cfg, runs_dir / f"new-{TODAY}.md", "NEW since last run")

    # JSON for the dashboard
    payload = {"generated": str(TODAY), "count": len(scored), "new_count": len(new),
               "roles": []}
    for rank, j in enumerate(scored, 1):
        payload["roles"].append({
            "rank": rank, "title": (j.get("title") or "").strip(),
            "company": (j.get("company") or "").strip(), "source": j["source"],
            "url": j.get("url", ""), "salary": fmt_salary(j), "score": j["_score"],
            "focus": j["_focus"], "contact": j.get("contact", ""),
            "why": j["_hits"], "new": j.get("url") in new_urls,
        })
    (runs_dir / "matches.json").write_text(json.dumps(payload, indent=1))
    print(f"\n{len(scored)} high-match roles ({len(new)} new) "
          f"-> matches.md + runs/new-{TODAY}.md + runs/matches.json", file=sys.stderr)


def write_md(jobs, cfg, path, label):
    lines = [
        f"# Job Radar — {label}",
        f"\n**Run:** {TODAY} · **Sources:** RemoteOK, Remotive, HN Who-is-Hiring · "
        f"**Filter:** India-eligible, focus lanes (web3/founding/AI), score ≥ {cfg['min_score_to_show']}",
        f"\n**{len(jobs)} roles.** Score = weighted skill overlap + focus-lane boost. "
        "Match a resume (W3/AI/FS) and reach out — see ../outreach/.\n",
        "| # | Role @ Company | Source | Apply / Post | Salary | Score | Contact | Why it matched |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for i, j in enumerate(jobs[:80], 1):
        why = ", ".join(j["_hits"][:6])
        title = (j.get("title", "") or "").replace("|", "/").strip()[:60]
        comp = (j.get("company", "") or "").replace("|", "/").strip()[:28]
        url = j.get("url", "")
        contact = j.get("contact", "")
        contact = f"[@{contact}](https://news.ycombinator.com/user?id={contact})" if contact else "—"
        lines.append(
            f"| {i} | {title} @ **{comp}** | {j['source'].split('(')[0].strip()} "
            f"| [link]({url}) | {fmt_salary(j)} | {j['_score']} | {contact} | {why} |"
        )
    if not jobs:
        lines.append("\n_No new matches this run._")
    path.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
