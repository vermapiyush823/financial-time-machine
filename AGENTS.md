# What-If Financial Time Machine (FTM) — AGENTS.md

This file is the authoritative engineering rulebook for all AI coding agents and contributors working in this repository. Before starting any task, read this file and reference `docs/ftm-srs-report.pdf` for domain requirements.

---

## 1. Repository Topology & Tech Stack Lock

```text
.
├── apps/
│   ├── web/        # Next.js (App Router), TypeScript (strict), Tailwind CSS, Vitest
│   └── api/        # FastAPI, Python 3.12, Pydantic v2, LangGraph, Gemini SDK, Pytest
├── shared/         # math-test-vectors.json (Cross-language source of truth)
├── docs/           # ftm-srs-report.pdf (SRS & HLD/LLD specifications)
└── AGENTS.md       # Project rules (this file)
```

### Approved Stack
- **Frontend (`apps/web`):** Next.js App Router, strict TypeScript, pure Tailwind CSS, Vitest.
- **Backend (`apps/api`):** FastAPI, Python 3.12+, Pydantic v2, LangGraph, official Gemini Python SDK, `motor` (async MongoDB), `redis.asyncio`, Pytest.
- **Data & Search:** MongoDB Atlas (Documents + Vector Search + BM25 Atlas Search), Redis (scenario hash caching + rate limiting).

### Strictly Forbidden
- Do **NOT** install heavy animation or UI bloat libraries (e.g., Framer Motion, GSAP, Material UI, Chakra UI).
- Do **NOT** use legacy LangChain chains (`LLMChain`, `RetrievalQA`). Use **LangGraph** + native SDK structured outputs.
- Do **NOT** add a separate vector database (Pinecone, Chroma, Qdrant); use MongoDB Atlas Vector + BM25 Search.

---

## 2. Zero LLM Math & Cross-Language Parity (Critical)

- **Deterministic Code Only:** Never delegate arithmetic, 60-month cashflow projections, Indian FY 2026-27 tax slabs (New/Old regime), Section 87A rebate, LTCG/STCG tax, inflation, EMI, SIP compounding, or runway math to an LLM.
- **Dual Implementations:**
  - Client-side (60fps slider updates, 0ms latency): `apps/web/src/lib/math.ts`
  - Server-side (authoritative Ground Truth): `apps/api/app/engine/math_engine.py`
- **Zero-Drift Lock:** Both engines must pass 100% of test cases in `shared/math-test-vectors.json` with identical outputs.
- **Rounding Convention:** Standardize rounding across Python and TypeScript (nearest whole rupee for display/outputs; avoid floating-point drift by keeping consistent step-order in the 60-month loop).
- Whenever you modify either math engine, you **MUST** update both implementations and run both `pytest` and `vitest`.

---

## 3. Strict Contracts & Git-Style Branching State

- **Backend Validation:** All API inputs, agent outputs, tool inputs, and DB payloads in `apps/api/` must use **Pydantic v2** (`apps/api/app/schemas/contracts.py`).
- **Frontend Mirroring:** Maintain exact matching TypeScript interfaces in `apps/web/src/types/` with `strict: true` and **zero `any` types**.
- **Git-Style Data Model:**
  - `baseline_profiles` stores the user's base financial snapshot once.
  - `scenario_branches` stores only lightweight `overrides.events` (delta/patch), `parentBranchId` (for forking), `scenarioHash`, `groundTruth`, and `agentVerdicts`. Never duplicate full baseline profiles inside branch documents.
- **Canonical Hashing:** Compute `scenarioHash` as `SHA-256` of canonically sorted JSON `{ baseline, overrides }` for Redis cache lookups (`ftm:verdict:{scenarioHash}`, 24h TTL).

---

## 4. Multi-Agent Orchestration & SSE Streaming Rules

- **LangGraph DAG Flow:**
  1. `math_node`: Executes `math_engine.py` and produces immutable `GroundTruthReport`.
  2. `swarm_node`: Runs `TaxOptimizer`, `RiskAnalyst`, and `CareerStrategist` **concurrently** (`asyncio.gather(..., return_exceptions=True)`).
  3. `synthesizer_node`: Runs `LeadSynthesizer` to resolve inter-agent conflicts and emit `overallVerdict` (`GO` | `CONDITIONAL_GO` | `NO_GO`), `conflictSummary`, and `safeCondition`.
- **Fault Isolation:** Never let a single agent failure/timeout crash the stream. Emit an `error` event with `recoverable: true` and proceed with remaining valid verdicts.
- **Strict SSE Event Contract (`/api/branches/analyze`):**
  Only emit these event types:
  - `ground_truth` (emitted immediately after math node)
  - `cache_hit` (if Redis hits; close stream immediately)
  - `rag_lookup` (when Tax/Risk agent invokes RAG)
  - `agent_done` (streamed per agent as soon as it finishes)
  - `synthesizer_done`
  - `error`
  - `done`
- **Numeric Grounding Guardrail:** Agents must reference figures strictly from `GroundTruthReport`. Never invent unverified rupee amounts or percentages.

---

## 5. Indian Finance Hybrid RAG Rules

- **Tool Binding:** Bind `search_finance_docs(query, topic, regime)` **only** to `TaxOptimizer` (primary) and `RiskAnalyst` (secondary). Do not bind it to `CareerStrategist` or `LeadSynthesizer`.
- **Table-Aware Ingestion:** Chunk curated Markdown docs (`apps/api/data/finance_docs/`) by section headings (`##`). Never split Markdown tax tables across chunks.
- **Strict Metadata Filtering:** Every chunk must include `{ financialYear, regime, topic, sourceDoc, sectionRef }`. Hard-filter on `financialYear == "2026-27"` before vector/keyword ranking.
- **Hybrid Retrieval:** Combine `$vectorSearch` (top 10) + `$search` BM25 (top 10) via **Reciprocal Rank Fusion (RRF)** and return top 3 chunks.
- **Anti-Hallucination Fallback:** If retrieval scores fall below threshold, return `"NO_VERIFIED_DOC_FOUND"`. Prompts must strictly forbid inventing Indian Income Tax / SEBI / RBI section numbers when no document is returned.

---

## 6. UI/UX & Anti-AI-Slop Design System

- **Aesthetic:** Minimalist, high-contrast dark mode inspired by Linear / Vercel / modern fintech workstations.
- **Strictly Avoid AI-Slop:**
  - **NO** neon gradients, purple/cyan glows, heavy glassmorphism, floating orbs, decorative emojis, or generic marketing fluff.
  - Use flat, crisp surfaces (`#09090B` / `#0E1013`), `1px` hairline borders (`#27272A`), and **one** restrained semantic accent strictly for data deltas (green/red/amber) or active focus states.
- **Financial Typography:** Every currency figure (`₹`, Lakhs, Crores), percentage, and month counter **MUST** use `tabular-nums` (monospace or `font-variant-numeric: tabular-nums`) so numbers never jitter while dragging sliders.
- **Hybrid Performance:** Slider adjustments must compute locally via `apps/web/src/lib/math.ts` at 60fps with zero network requests. Trigger `/api/branches/analyze` only on explicit user action ("Analyze").

---

## 7. Security, Privacy & Configuration

- Never hardcode API keys, MongoDB URIs, or Redis URLs. Load exclusively from environment variables via `apps/api/app/core/config.py` and `apps/web/.env.local`.
- **PII Stripping:** Never send user names, emails, or personal identifiers in LLM prompts—only pass anonymized numeric parameters and scenario events.
- Keep `.env.example` updated whenever a new environment variable is introduced.

---

## 8. Incremental Build & Verification Protocol

1. **Scope Discipline:** Execute **ONLY** the requested phase/module. Do not prematurely scaffold future phases or refactor unrelated files.
2. **No Silent Mocking:** Never silently fall back to fake/hardcoded data when MongoDB, Redis, or Gemini fails. Return explicit errors and surface clear UI states.
3. **Mandatory Verification Before Completion:**
   - Backend changes: Run `pytest` and verify FastAPI startup/imports have zero errors.
   - Frontend changes: Run `npx vitest run` and `npm run lint` / `npx tsc --noEmit`.
   - Math changes: Verify both `pytest` and `vitest` pass against `shared/math-test-vectors.json`.
4. **Clean Commits / Diffs:** Keep functions small, single-purpose, and readable with concise variable names and zero redundant boilerplate comments.