# Design Doc — AAVE V3 Liquidation Monitor (Aptos)

**Author:** Lopinti Abhijeeth Baba · **Status:** Shipped · **Type:** Design doc / ADR

## 1. Context & problem
AAVE V3 lending positions become liquidatable when a borrower's **health factor (HF)** drops below 1.0 as collateral/borrow prices move. On Aptos, there was no off-the-shelf, real-time view of *which* positions were approaching liquidation. The goal was a system that scans **all** AAVE V3 user positions on-chain in real time and surfaces the ones at risk, ranked by urgency.

## 2. Goals / non-goals
- **Goals:** real-time HF for every active position; rank/tier by liquidation risk; no dependence on a third-party indexer; a dashboard a human can scan in seconds.
- **Non-goals:** executing liquidations; historical backfill/analytics (separate concern); multi-protocol support (V3-only for v1).

## 3. Key decisions

**D1 — Read on-chain state directly via Aptos RPC, not a subgraph/indexer.**
Liquidation is latency-sensitive; an external indexer adds a staleness window and an availability dependency I don't control. Reading account resources straight from RPC keeps the data as fresh as the chain and removes a third party. *Trade-off:* I own rate-limit handling and pagination myself.

**D2 — Decode SmartTable buckets + resolve bitmap-encoded positions.**
AAVE stores each user's enabled collateral/borrow reserves as a **bitmap**, and user data lives in **SmartTable** buckets rather than a flat list. The indexer reads the buckets and decodes the bitmap to learn *which* assets each user actually holds — so I only price and compute what's relevant per user instead of scanning every reserve for everyone.

**D3 — Separate the position-discovery loop from the price loop.**
Positions change slowly (new borrows/repays); prices move constantly and are what actually flips HF. So oracle prices poll on a tighter cadence than position discovery, and HF is recomputed against the freshest prices without re-walking every bucket each tick.

**D4 — Tier by HF bands + histogram, not a raw list.**
A flat list of thousands of positions is unreadable. Bucketing into risk tiers (e.g., <1.05 critical → safe) plus a health-factor histogram lets the dashboard answer "how much is about to blow up right now?" at a glance; tier filtering drills in.

## 4. Architecture
```
Aptos RPC ──> Go indexer ──> SmartTable walk ──> bitmap decode ──> per-user reserves
                  │                                                       │
            oracle price poll (tight loop) ───────────────> HF compute ──┘
                                                                  │
                                              tiered/ranked state (JSON API)
                                                                  │
                                          React dashboard (live auto-refresh,
                                          HF histogram, tier-based filtering)
```
- **Backend:** Go — concurrency for parallel RPC reads, strong fit for the polling/decoding work.
- **Frontend:** React/TypeScript — live auto-refresh, health-factor histograms, tier filters.

## 5. Trade-offs & risks
- **RPC rate limits / full-scan cost:** scanning all positions every cycle is expensive; mitigated by separating the loops (D3) and only pricing decoded reserves (D2).
- **Staleness window:** bounded by price-poll cadence; tighter polling = more RPC load. Tunable.
- **No event-driven updates in v1:** discovery is poll-based, not subscription-based.

## 6. What I'd change next
- Move position discovery to **event-driven / incremental** updates (react to borrow/repay/liquidation events) instead of full periodic walks.
- Add a **caching layer** for decoded reserves keyed by position version, so only changed users are re-decoded.
- Alerting (Telegram/webhook) on tier transitions, not just a dashboard.

> *This documents the system as built; see github.com/captain272 for the implementation.*
