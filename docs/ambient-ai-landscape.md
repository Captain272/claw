# Ambient & Memory AI — Landscape, Architecture & Build Guide

A working comparison of four products in the "AI that lives next to you" space —
**Supermemory**, **Minimi**, **Clicky**, and **Claw** (ours) — covering what each *is*,
how it's *built*, the *tech stack*, the *core concept*, and *how you'd build one yourself*.

> TL;DR of the categories:
> - **Supermemory** = memory **infrastructure** (an API devs plug into).
> - **Minimi** = memory **appliance** (a consumer app that feeds Claude your history).
> - **Clicky** = voice **screen-agent** (talks + points at your screen).
> - **Claw** = voice **agent with its own memory** (talks + acts + remembers in your vault).
>
> First two are *memory you give to an assistant*. Last two *are* the assistant.

---

## 1. The mental model

Every product here is some combination of four primitives:

```
   CAPTURE ───► STORE ───► RETRIEVE ───► ACT
  (mic/screen/  (vector DB/  (search/      (answer / click /
   files/apps)   markdown)    MCP/RAG)      type / automate)
```

- **Supermemory**: STORE + RETRIEVE as a service. No capture device, no actions.
- **Minimi**: CAPTURE (passive) + STORE + RETRIEVE (via MCP). No actions.
- **Clicky**: CAPTURE (voice+screen) + ACT (point/click). Minimal memory.
- **Claw**: all four — CAPTURE (voice+screen) + STORE (Obsidian) + RETRIEVE (recall) + ACT.

The hard, defensible part is different for each: for memory products it's **retrieval
quality**; for agents it's **acting reliably on a real machine**.

---

## 2. Side-by-side

| | **Supermemory** | **Minimi** | **Clicky** | **Claw (ours)** |
|---|---|---|---|---|
| **Category** | Memory API / infra | Ambient-memory app | Voice screen-agent | Voice agent + memory |
| **User** | Developers/enterprise | End users | End users | You (personal) |
| **Capture** | You POST docs / connectors | Passive screen recording | Push-to-talk + screenshot | Voice (VAD) + screenshot |
| **Store** | Cloud vector + graph | Local vector DB | (little) | Obsidian markdown vault |
| **Retrieve** | Hybrid vector+keyword <300ms | Vector search | n/a | Keyword over markdown |
| **Act on machine** | ❌ | ❌ | ✅ cursor point/click | ✅ point/click + type |
| **Surface** | API/SDK/MCP | Background app + MCP | Menu-bar + overlay | Menu-bar app + voice |
| **LLM** | (yours) | Claude (via MCP) | Claude (streaming) | Claude sub / multi-provider |
| **STT** | n/a | Deepgram | AssemblyAI | parakeet-mlx (local) |
| **TTS** | n/a | n/a | ElevenLabs | macOS / speechSynthesis |
| **Privacy** | Cloud SaaS | Local store, cloud APIs | Cloud APIs | Local STT, own vault, no keys |
| **Cost** | Paid SaaS | Freemium + cloud usage | API usage | ~free (Claude sub) |

---

## 3. Per-product deep dive

### 3.1 Supermemory — "the memory layer for AI agents"
**Concept.** Memory-as-infrastructure. You don't talk to Supermemory; your *app* does.
It ingests content, builds a searchable knowledge graph, and serves relevant context
back to whatever LLM/agent you're building.

**Tech stack (inferred from their site).**
- API-first: REST + TypeScript/Python SDKs + an **MCP server**.
- Custom **vector graph engine** with "ontology-aware connections" (entities + relations,
  not just embeddings).
- **Hybrid search**: vector similarity + keyword (BM25-style), sub-300ms.
- Multi-format extractors: PDF, web pages, images, audio.
- Pre-built connectors: Notion, Google Drive, S3, Gmail.

**Architecture.**
```
your app ──POST /documents──► ingest ──► extract+chunk ──► embed + entity-link
                                                                │
your app ──GET  /search ◄── hybrid retrieval (vector+keyword+graph) ◄── store
                     └──► MCP server ──► Claude/agents call it as a tool
```

**How you'd build a mini version.**
- Store: Postgres + `pgvector` (or Qdrant/Weaviate).
- Ingest endpoint: chunk text (~500 tok), embed (OpenAI/Gemini/local `bge`),
  upsert with metadata.
- Retrieve: hybrid = vector top-k ∪ keyword top-k, then re-rank (cross-encoder or LLM).
- Graph: extract entities/relations with an LLM, store edges; expand neighbors at query.
- Expose via FastAPI + a thin **MCP server** (`@modelcontextprotocol/sdk`) so any agent
  can call `search_memory`.
- Hard part: **retrieval quality** (chunking, re-ranking, recency weighting), and
  multi-tenant isolation.

---

### 3.2 Minimi — "ambient memory for Claude"
**Concept.** A consumer appliance that **passively records what you do on your Mac**
(tabs, docs, calls, chats) and exposes it to Claude through a remote MCP connector.
You add one URL to Claude.ai and Claude suddenly "knows what you did today."

**Tech stack (from their site + observed onboarding).**
- Native **macOS app** (`.dmg`, arm64).
- **On-device vector DB** for captured activity.
- **Deepgram** for meeting/call transcription; **Gemini** for embeddings.
- A hosted **MCP server**; you paste its per-account URL into Claude.ai → "Add custom
  connector." That URL carries an **auth token tied to your Google login** (treat as secret).

**Architecture.**
```
macOS app: watchers (accessibility API / screen / app events) ─► capture stream
        ─► transcribe (Deepgram) + embed (Gemini) ─► local vector DB
                                                          │
Claude.ai ──MCP (remote URL)──► Minimi MCP server ──► semantic search over your memory
```

**How you'd build a mini version.**
- Capture: macOS Accessibility API + `NSWorkspace` app/tab events; screenshots via
  ScreenCaptureKit on an interval; system-audio/mic for meetings.
- Transcribe + embed; store in a local vector DB (sqlite-vss / Chroma).
- Build an **MCP server** exposing `search`, `recent_threads`, `meeting_memory`.
- Connect to Claude.ai as a custom connector (remote MCP URL with OAuth).
- Hard part: **privacy/consent** (you're recording everything), storage growth, and
  signal-vs-noise in passive capture.

---

### 3.3 Clicky (farzaa/clicky) — "a buddy next to your cursor"
**Concept.** A voice screen-agent. Push-to-talk, it sees your screen, talks back, and
**flies the cursor to UI elements** to guide you. Education/assist framing.

**Tech stack (from the repo).**
- **Swift** (~95%) — menu-bar app, two transparent `NSPanel`s (control + full-screen overlay).
- **Cloudflare Worker** (TS) as an API proxy ("app → Worker → APIs").
- **AssemblyAI** real-time STT over WebSocket.
- **Claude** via streaming SSE.
- **ElevenLabs** TTS.
- **ScreenCaptureKit** for screen; cursor automation via CGEvent.

**The key trick — `[POINT:x,y:label:screenN]`.** Claude embeds coordinate tags in its
reply; the app parses them and warps/animates the cursor there. Simple, no computer-use
loop. (We ported this into Claw.)

**Architecture.**
```
hotkey ─► record ─► AssemblyAI (WS) ─► transcript ─┐
screenshot (ScreenCaptureKit) ─────────────────────┤
                                                    ▼
                                Worker ─► Claude (SSE) ─► text + [POINT:x,y]
                                                    │
                          parse [POINT] ─► CGEvent warp cursor / overlay
                          speak reply ◄── ElevenLabs
```

**How you'd build a mini version.**
- Swift menu-bar app + global hotkey + ScreenCaptureKit screenshot.
- Send {audio→STT transcript, screenshot} to a vision LLM; prompt it to answer **and**
  emit `[POINT:x,y]`.
- Parse coords, scale image px → screen points (Retina = 2×), `CGWarpMouseCursorPosition`.
- TTS the reply.
- Hard part: **coordinate grounding accuracy** + multi-monitor scaling.

---

### 3.4 Claw (ours) — "voice agent with its own memory"
**Concept.** A keyless, local-first voice companion: you talk, it researches, **acts on
your screen** (point/click/type), and **remembers in your own Obsidian vault**. Runs on
your Claude subscription — no API keys.

**Tech stack.**
- **Brain**: Python + FastAPI (`core/`), loopback `:8848`. Lane router.
- **Front-end**: Electron menu-bar app (`voice-app/`), in-window mic capture
  (getUserMedia), waveform UI, `speechSynthesis` TTS. App auto-boots the brain (`backend.ts`).
- **STT**: `parakeet-mlx` — local on Apple Silicon, no cloud, no key.
- **LLM**: `claude -p` (Claude subscription, keyless) → multi-provider failover chain
  (OpenRouter/Novita/Fireworks/…) when keys exist.
- **TTS**: OS voice (`speechSynthesis` in-app / `say`).
- **Memory**: Obsidian vault — plain markdown notes + `[[wikilinks]]` graph + daily log;
  syncs OpenClaw memory in.
- **Act**: `mouse-controller.swift` (CGEvent move/click/type) + clicky's `[POINT]` trick
  via `claude -p` vision (keyless).

**Architecture.**
```
Electron app (mic perm) ─► getUserMedia + energy VAD ─► WAV ─┐
 hotkey / button                                             ▼
                       FastAPI brain :8848  /listen ─► STT (parakeet) ─► router
   lanes: fast | research(Brave) | recall(vault) | capture | point/click(vision) | agent
                                  │                         │
                       Obsidian vault (memory)     mouse-controller.swift (act)
   reply ◄── claude -p (keyless) ──┘     speechSynthesis speaks it in-app
```

**Six lanes** (`core/router.py`): fast chat, web research→saved note, recall-from-vault,
fact capture, screen point/click, OpenClaw agent/tools.

**Hard parts we hit (and fixed):** mic permission (must capture *in* the app, not a
spawned helper); keyless operation (`claude -p`); half-duplex turn-taking; Retina
coordinate scaling.

---

## 4. How to choose / what to build

- **Building an app that needs memory?** → use **Supermemory** (don't build memory infra).
- **Want Claude to know your daily activity?** → **Minimi** (or build passive capture).
- **Want on-screen guidance/clicking?** → **Clicky** pattern (`[POINT]` + CGEvent).
- **Want a private voice copilot that acts + remembers your data?** → **Claw**.

**The synthesis (where Claw is headed):** keep Claw the *agent*, but borrow:
1. **Supermemory-style retrieval** — replace keyword search with vector+graph (embeddings)
   for smarter recall.
2. **Minimi-style passive capture** — optionally log active app/doc context.
3. **Clicky's streaming** — WS STT + streaming LLM/TTS for a live back-and-forth feel.
4. **Claw-as-MCP-server** — expose the vault as an MCP URL so Claude.ai/Cursor can query
   *your* memory (exactly how Minimi plugs into Claude — but it's your data).

---

## 5. Common build stack cheat-sheet

| Need | Cheap/local | Hosted |
|---|---|---|
| STT | parakeet-mlx, whisper.cpp | AssemblyAI, Deepgram, Groq |
| LLM | `claude -p`, Ollama, MLX | Claude/OpenAI API, OpenRouter |
| TTS | macOS `say`, speechSynthesis, Kokoro | ElevenLabs, Cartesia |
| Vector store | sqlite-vss, Chroma, pgvector | Pinecone, Qdrant Cloud, Supermemory |
| Screen capture | ScreenCaptureKit, `screencapture` | — |
| Cursor/keys | CGEvent (Swift), pyautogui | — |
| Memory graph | Obsidian markdown + `[[links]]` | Supermemory ontology graph |
| Agent↔app glue | **MCP server** (the connector standard) | — |

**MCP is the connective tissue** across all of these — it's how a memory/tool service
exposes itself to Claude/Cursor/agents. If you build one thing, make it an MCP server.
