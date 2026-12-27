# Twiggy Genie — Architecture

## Component Overview

```
Browser (HTML/CSS/JS) ── login ──► Firebase Auth
   │
   ├── REST (/api/profile, /api/cart, /api/orders) ──► FastAPI ──► Commerce Service
   │                                                                   │       │
   └── Chat SSE (/api/chat) ──► Genie Agent ◄──► Groq / OpenRouter     │       │
                                    │                                  │       │
                                    └── MCP Client (Streamable HTTP)   │       │
                                                    │                  │       │
External MCP Client ───────────────────────────► /mcp (8 tools) ───────┘       │
                                                    │                          ▼
                                                In-Memory Catalogue      Firestore / Memory
                                                (120 rest, 3000 dish)    (profiles, carts,
                                                                          confirmations, orders)
```

## Key Design Decisions

1. **Single Authoritative Commerce Layer (`app/commerce.py`)**
   Both REST endpoints and the 8 `/mcp` tools call the exact same async Python functions. No client or prompt can bypass diet, allergen, closed-restaurant, budget, or confirmation checks.

2. **Server-Side Confirmation ID (`preview_order` → `place_order`)**
   `preview_order` stores a single-use `confirmation_id` (300s TTL) bound to `user_id`, `cart.version`, `profile.profile_version`, `total`, and `address_snapshot`. Any cart or profile edit increments the version and invalidates prior confirmations. Orders strictly above ₹2,000 require two sequential `place_order` calls (first returns `SECOND_CONFIRMATION_REQUIRED` with a fresh `confirmation_id`).

3. **Prompt Injection Defense (`app/safety.py`)**
   Restaurant `description` fields are stripped from all MCP/AI responses (`sanitize_restaurant` uses an explicit field allowlist).

4. **Data Model (In-Memory Catalogue + Firestore)**
   - **In-Memory (Read-Only):** `restaurants.json` (120 restaurants `R001`–`R120`) and `dishes.json` (3,000 dishes `D0001`–`D3000`) indexed at startup (0 Firestore reads for search/menus).
   - **Firestore Collections:**
     - `users/{user_id}`: `city`, `address`, `lat`, `lng`, `diet`, `allergens`, `default_budget`, `profile_version`.
     - `carts/{user_id}`: `restaurant_id`, `items`, `active_exclusions`, `active_budget`, `version`.
     - `confirmations/{confirmation_id}`: `user_id`, `cart_version`, `profile_version`, `total`, `expires_at`, `stage` (`initial` | `high_value_final`), `used`.
     - `orders/{order_id}`: `user_id`, `restaurant_id`, `items`, `total`, `eta_minutes`, `address_snapshot`, `placed_at`, `cancelled_at`.
     - `eval_sessions/{token_digest}`: `user_id`, `expires_at`.

5. **Timestamp-Based Order Lifecycle Simulator**
   Order stages (`PLACED` 0s → `ACCEPTED` 10s → `PREPARING` 20s → `OUT_FOR_DELIVERY` 35s → `DELIVERED` 50s) are computed on read from `placed_at` and `cancelled_at`, surviving server restarts with zero background workers.

## Trade-Offs
- **In-memory catalogue vs. Firestore queries:** Scanning 3,000 dishes in Firestore per search would exhaust the 50,000/day free Spark read limit in ~16 searches. Keeping the static dataset in memory gives sub-millisecond filtering and zero read cost, at the trade-off that menu updates require a restart.
- **Single FastAPI deployment vs. separate microservices:** Hosting REST, `/mcp`, and static UI in one async FastAPI process simplifies deployment on Render's free tier and shares one `commerce.py` module, while still keeping `/mcp` cleanly decoupled over Streamable HTTP.
- **Straight-line Haversine ETA vs. live maps routing:** Uses Haversine distance at 25 km/h + `prep_minutes` (with fixed city-centre fallback for city-only eval profiles) to avoid paid Maps API dependencies.
