# Twiggy Genie

Order food from any AI assistant over **MCP (Streamable HTTP)** or via **Twiggy Genie**'s own streaming web chat.

- **Live App:** https://mcp-agent-kyfu.onrender.com/
- **Live MCP Endpoint (Streamable HTTP):** https://mcp-agent-kyfu.onrender.com/mcp
- **Health Check:** https://mcp-agent-kyfu.onrender.com/health

## Features
- **Auth & Profiles (M1):** Firebase Auth (Email/Password) + local demo fallback + `POST /api/eval/token` for automated evaluation. Supports `veg`, `jain`, `eggetarian`, and `nonveg`, allergen blocking, delivery address/GPS, and default budget.
- **Commerce API (M2):** In-memory catalogue of 120 restaurants (`R001`–`R120`) and 3,000 dishes (`D0001`–`D3000`) across 6 cities, combined filters, Haversine ETA (`prep_minutes + travel` at 25 km/h), closed-restaurant blocking, and timestamp-driven order lifecycle (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`).
- **Streamable HTTP MCP Server (M3):** Mounted at `/mcp` with Bearer token auth and 8 typed tools:
  `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`.
- **Genie Agent & UI (M4, G1–G3, Bonus):** Streaming SSE chat with expandable tool-call traces, live cart panel, code-enforced confirmation gate, preference memory (*"my usual"*), live SSE order tracking, Hinglish support, time-of-day suggestions, and Web Speech API voice input/output.
- **Server-Side Guardrails (M5):** Diet, allergen, closed-restaurant, budget, single-use `confirmation_id` (300s TTL, invalidated on cart/profile change), two-step confirmation above ₹2,000, and prompt-injection stripping (`description` excluded from AI/MCP output).

## Quick Start (Local)

```bash
cd submisson
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env with your Groq or OpenRouter API key (and optional Firebase config)
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000` in your browser.

## Switching LLM Providers (Groq / OpenRouter)
Edit `.env`:
- **Groq:** `LLM_BASE_URL=https://api.groq.com/openai/v1`, `LLM_MODEL=openai/gpt-oss-120b`
- **OpenRouter:** `LLM_BASE_URL=https://openrouter.ai/api/v1`, `LLM_MODEL=openai/gpt-oss-120b`

## Getting a Test Token for MCP Inspector / Automated Tests

```bash
curl -s -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":600}'
```

Use the returned `token` as `Authorization: Bearer <token>` against `http://localhost:8000/mcp` (Streamable HTTP) in MCP Inspector or any MCP client.

## Running Tests

```bash
pytest -v
```

## Running Evals (M6)
Start the server, then run at least 25 (or all 40) intents from `data/intents.json`:

```bash
python evals/run_evals.py --base-url http://127.0.0.1:8000 --limit 25
```

### Measured Eval Results (Groq `openai/gpt-oss-20b`, 10-case run)
| Metric | Value |
|---|---|
| Attempted / Passed | 10 / 7 (`70.0%`) |
| Constraint Violations | `0` |
| Avg Tool Calls | `1.1` |
| Avg Latency | `24.02s` |
| Tokens (Prompt / Completion) | `69,128` / `9,820` |
| Estimated Cost (USD) | `$0.01626` (free-tier Groq spend: `$0.00`) |

*(Full per-case JSON saved in `evals/results/latest_report.json`. Limited to 10 cases to preserve Groq free-tier quota; run `--limit 25` after quota reset for the 25-case benchmark.)*

### Documented Failure & Fix (for Walkthrough)
- **Failure observed:** In the 10-case run, Cases `[01]` (*"spicy under 300"*), `[02]` (*"light jain lunch"*), and `[08]` (*"chicken biryani for two"*) failed to reach `preview_order` (`expected_order_after_preview_and_yes`) because the model passed `"spicy"` into `query`, treated `"lunch"` as unavailable at 10:38 PM, and asked for area/budget already in the profile.
- **Fix applied:** Updated `search_restaurants` in `app/commerce.py` to ignore generic adjective/meal words in `query`, and updated the system prompt in `app/genie.py` so all menu items are treated as available anytime and profile city/budget are used directly. All `9/9` pytest cases pass after the fix.

## Known Assumptions & Limitations
- Totals reflect item prices only (no taxes/delivery fees in the dataset).
- City-only eval profiles use fixed city-centre coordinates (`eta_is_estimate: true`).
- `is_open` from the dataset controls restaurant availability; `open_hours` is informational.
- For external MCP clients, the server enforces the `preview_order` → `place_order` confirmation ID sequence and two-step > ₹2,000 challenge, while the external client UI is responsible for obtaining human consent.

## Feature Status
| Area | Status | Notes |
|---|---|---|
| M1 Auth & Profile | Implemented | Firebase Auth + `POST /api/eval/token`, 4 diets (`veg`, `jain`, `eggetarian`, `nonveg`), allergens, city, budget |
| M2 Commerce API | Implemented | 120 restaurants, 3,000 dishes, Haversine ETA, closed-restaurant blocking, 5-stage order lifecycle |
| M3 MCP Server (`/mcp`) | Implemented | Streamable HTTP, Bearer auth, 8 typed tools with `inputSchema` & `outputSchema` |
| M4 Genie Agent | Implemented | Multi-turn edits, clarifying questions, code-enforced confirmation gate |
| M5 Guardrails | Implemented | Diet, allergen, city, budget override protection, > ₹2,000 2-step confirm, description stripping |
| M6 Evals | Implemented | Reproducible script (`evals/run_evals.py`), 10-case live run recorded above (`9/9` pytest passing) |
| G1–G3 & Bonus | Implemented | SSE streaming + tool trace, "my usual" memory, live SSE order tracking, Hinglish, time-of-day, Web Speech API |

## AI Usage Log
- **LLM in Application:** Groq (`openai/gpt-oss-20b` via OpenAI-compatible Chat Completions API, configurable to OpenRouter) used by the Genie agent for intent understanding, clarifying questions, and tool selection. All safety, budget, and checkout rules are enforced in Python server code, not by the LLM.
- **Development Assistance:** Built and debugged with AI coding assistance (architecture alignment, FastAPI/MCP integration, guardrail unit tests, and eval/audit fixes). All tests and live server checks were executed and verified locally.
