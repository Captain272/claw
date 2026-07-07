# LinkedIn Profile — Rewrite & Fix List

Audited from profile screenshots 2026-05-29. Ordered by impact.

## 🔴 CRITICAL — consistency with your resume (fix first)
A recruiter cross-checks resume ↔ LinkedIn. Right now they don't match:
1. **Title:** LinkedIn says **"Builder"** @ Hamhey; resume says **"Founding Engineer & CTO."** → Change LinkedIn to **"Founding Engineer"** (drop the cute title; "Builder" is invisible to recruiter search + reads junior).
2. **Hamhey dates:** LinkedIn **Jul 2025–Present**; resume **Oct 2024–Present.** → Pick ONE true date, fix both.
3. **KNInnovate (resume) vs "Stealth AI Startup" (LinkedIn), both ~Dec 2024.** Same job? → Use the **same name** in both places.
4. **AWS SAA-C03:** claimed on resume, **NOT in your LinkedIn certs.** → If you didn't pass it, remove it from the resume. An unverifiable cert is a fast reject. (Your real certs — Andrew Ng DL, CockroachDB — are fine.)
5. **Location:** profile shows "India / Hyderabad"; you're Bangalore. → Set to **Bengaluru, India**.

## 0. Experience cleanup (fixes the "unstable / job-hopper" read)

**Problems:** Hamhey listed twice (conflicting dates+cities); Straw Hat XYZ overlaps ModelsLab as two full-time roles; too many short/old stints; "Builder" title; stray Berlin location; "QA Automation" auto-tagged on every role.

**Target — one clean, non-overlapping entry per role:**
1. **Hamhey — Founding Engineer** · [TRUE start]–Present · Bengaluru · Remote
   → MERGE the two Hamhey entries into one. Drop "Builder". Pick ONE start date + ONE location.
2. **KNInnovate — AI & Backend Engineer** · Dec 2024–Jun 2025 · Remote
   → Rename "Stealth AI Startup" → **KNInnovate** to match your resume (same job, one name).
3. **Vtopia — Backend Developer** · Jul–Sep 2024
4. **StormHatt — Full-Stack Developer** · Jan–Jul 2024
5. **ModelsLab — Python Backend & AI Developer** · Jun 2023–Jan 2024
6. **Straw Hat XYZ — Web3 / Backend Engineer (Freelance)** · fix dates so it does NOT overlap ModelsLab, OR mark it **Freelance/Part-time** if it genuinely was concurrent. Lead this entry with **Solana Hacker House 2023** (your best web3 credential).
7. **Eigenvectors — AI & Blockchain Research Intern** · Dec 2021–Feb 2022 (keep — relevant)

**Cut or collapse** (reduces the short-stint clutter; you don't have to list everything):
- MeeBuddy, The Sparks Foundation, Teckzite (2021 college internships) → remove or keep only one. Four 2021 internships emphasize junior, scattered history.

**Per-role fix:** replace the auto "QA Automation / Version Control" skill tags with real ones (Python, FastAPI, Go, React, Solana, AWS…). Add 2–3 tight bullets with a metric each.

### ⚠️ One decision only you can make: when did Hamhey actually start?
- Resume says **Oct 2024**; LinkedIn says **Jun/Jul 2025**. These can't both be true.
- If **Oct 2024**, it overlaps KNInnovate (Dec 2024–Jun 2025) → frame Hamhey as part-time/side at first, then full-time, so it's honest.
- If **Jul 2025**, it's clean — but fix the resume to match.
- Pick the truth; I'll align resume + LinkedIn + profile to it.

## 1. Headline (your #1 search field — you have only 7 search appearances)
Pipe-delimited, keyword-dense. LinkedIn caps headlines at 220 chars. Lead with the
differentiator (Founding + Web3 + AI), THEN the stack — don't bury your edge at position #12.

**Chosen (213 chars — fits the 220 limit):**
> Founding & Web3 Engineer | Solana/DeFi | LLM/AI | Python | Node.js | React | Next.js | FastAPI | PostgreSQL | Redis | MongoDB | AWS | Docker | Serverless | Cloud-Native | System Design | Ships zero-to-one · Remote

Alt (Full-Stack emphasis, 216 chars — dropped MongoDB to fit):
> Founding · Full-Stack · Web3 Engineer | Solana/DeFi | LLM/AI | Python | Node.js | React | Next.js | FastAPI | PostgreSQL | Redis | AWS | Docker | Serverless | Cloud-Native | System Design | Ships zero-to-one · Remote

(Go / Solidity / TypeScript omitted for space — they're covered in Skills.)

> ⚠️ Only add "FinOps Practitioner" / "Architecture Reviewer" if defensible in an interview —
> otherwise they invite probing questions (same risk as the unverified AWS cert).

## 2. About section (you have NONE — this is the biggest single gap)
Members with a summary get ~3.9× the views. ~1.8k chars (LinkedIn limit 2,600). Paste:

> I'm a founding engineer who takes products from zero to live — alone, across the whole stack. I don't hand off the hard parts: backend, infra, AI, frontend, and the product calls all sit in my head at once, and I ship fast.
>
> At Hamhey I architected and shipped the entire Relocation AI platform (React + FastAPI + PostgreSQL) in 8 weeks → $100k raised, 500+ users. I built the async document pipelines (Celery + S3, 99% task success) and a unified LLM-orchestration loop over 10+ APIs that cut manual processing ~85%.
>
> Before that I built backends that hold up at scale: 300k+ users at ModelsLab (10k+ concurrent via Celery/Redis), automated systems at KNInnovate that captured ~80% of a major airline's accommodation bookings, and contract AI-training/evaluation work on a Meta project via Turing.
>
> On-chain is where I go deepest: Obsidia, a Solana trading engine (16-signal confluence, backtested across 2,160 parameter sets); an AAVE V3 liquidation monitor on Aptos (Go indexer decoding SmartTable buckets + bitmap positions, real-time oracle polling); and a multi-chain DeFi indexer across 5 chains. Exhibited at Solana Hacker House 2023.
>
> How I think about AI: the model isn't the engineer — you are. "AI builds everything" is a myth; you have to communicate with it, understand it, and optimize at each step, or neither the human nor the AI knows what's happening or why.
>
> Stack: Python · Go · TypeScript · Solidity · FastAPI · Node · React/Next.js · PostgreSQL · Redis · AWS · Docker · Solana/DeFi · LLM systems.
>
> Open to remote founding or senior engineering roles in web3, AI, or full-stack.
> 📧 abhijeeeth@gmail.com · 🔗 abhijeeth.vercel.app · 💻 github.com/captain272

## 3. Featured — replace the two old resume PDFs
You're currently featuring TWO different stale resumes (reinforces the inconsistency). Instead feature **proof of work**:
- 🔗 Obsidia (live): obsidia-sol.vercel.app
- 🔗 Portfolio: abhijeeth.vercel.app
- 🔗 AAVE V3 Liquidation Monitor (GitHub/demo)
- 📄 ONE canonical resume (pick web3 or full-stack from /resumes) — not two.

## 4. Skills — reorder (pin the top 3; they drive search)
Currently top skills are "QA Automation" and "Software Design" — wrong signal for your lane.
**Pin top 3:** Python · Solana / Web3 · LLM / AI (or FastAPI)
**Then add/keep:** Go, TypeScript, React, Solidity, asyncio, AWS, PostgreSQL, Celery, Smart Contracts, Next.js

## 5. Open-to-Work setting
- Switch locations/type to **Remote** (+ Bengaluru), not "Hyderabad · On-site · Hybrid · Remote".
- Consider switching the green #OPENTOWORK photo ring to **"Recruiters only"** — keeps the signal without the public desperation read. (Optional; your call.)

## 6. Activity — the long game (0 post impressions)
Founders hire people whose work they've seen. You already write good takes (your "AI is as smart as the handler" comment). Turn those into **posts**: build-in-public on Obsidia, web3, and AI-agent engineering, 1–2×/week from @CaptainAbhijee1 cross-posted here. This is what converts the founder/Twitter surface we wired into the radar.

## 7. Banner image
Plain gradient now. Add a simple banner: your tagline + product names (Obsidia / Hamhey). Low effort, looks intentional.
