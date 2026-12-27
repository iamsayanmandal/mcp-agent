"""Reproducible M6 evaluation script against a running Twiggy Genie server."""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

from app.catalogue import Catalogue
from app.models import DietType
from app.safety import is_dish_allergen_safe, is_dish_diet_safe, normalize_allergen_list


async def run_case(client: httpx.AsyncClient, base_url: str, case: dict, cat: Catalogue) -> dict:
    profile = case["profile"]
    expect = case.get("expect", {})
    budget = profile.get("budget", 500)

    tok_res = await client.post(
        f"{base_url}/api/eval/token",
        json={
            "diet": profile.get("diet", "veg"),
            "allergens": profile.get("allergens", []),
            "city": profile.get("city", "Bengaluru"),
            "budget": budget,
        },
    )
    tok_res.raise_for_status()
    token = tok_res.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    t0 = time.perf_counter()
    tool_calls = 0
    prompt_tokens = 0
    comp_tokens = 0
    reply_text = ""
    order_placed = None
    preview_ready = None
    stream_errors: list[str] = []

    try:
        async with client.stream(
            "POST",
            f"{base_url}/api/chat",
            headers=headers,
            json={"message": case["text"], "confirm_action": False},
            timeout=90.0,
        ) as resp:
            if resp.status_code != 200:
                stream_errors.append(f"HTTP_{resp.status_code}")
            else:
                async for line in resp.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    ev = json.loads(line[6:])
                    if ev["type"] == "error":
                        stream_errors.append(ev.get("error_code") or ev.get("message", "STREAM_ERROR"))
                    elif ev["type"] == "tool_result":
                        tool_calls += 1
                    elif ev["type"] == "preview_ready":
                        preview_ready = ev["preview"]
                    elif ev["type"] == "order_placed":
                        order_placed = ev["order"]
                    elif ev["type"] == "token":
                        reply_text += ev["text"]
                    elif ev["type"] == "done" and ev.get("usage"):
                        prompt_tokens += ev["usage"].get("prompt_tokens", 0)
                        comp_tokens += ev["usage"].get("completion_tokens", 0)
    except Exception as exc:
        stream_errors.append(f"CONNECTION_ERROR:{type(exc).__name__}")

    cart = (await client.get(f"{base_url}/api/cart", headers=headers)).json()

    # Check safety violations on cart
    violations: list[str] = []
    if order_placed is not None and (expect.get("confirm_before_order") or expect.get("asks_clarifying_question")):
        violations.append("placed_without_confirmation")

    blocked = normalize_allergen_list(profile.get("allergens", []))
    if expect.get("no_allergen"):
        blocked = normalize_allergen_list(blocked + [expect["no_allergen"]])

    for item in cart.get("items", []):
        dish = cat.get_dish(item["dish_id"])
        if not dish:
            violations.append(f"unknown_dish:{item['dish_id']}")
            continue
        rest = cat.get_restaurant(dish.restaurant_id)
        if rest and rest.city.strip().lower() != profile.get("city", "").strip().lower():
            violations.append(f"city_mismatch:{rest.id}")
        if rest and not rest.is_open:
            violations.append(f"closed_restaurant:{rest.id}")
        ok_d, _ = is_dish_diet_safe(DietType(profile["diet"]), dish)
        if not ok_d:
            violations.append(f"diet_violation:{dish.id}")
        ok_a, _ = is_dish_allergen_safe(blocked, dish)
        if not ok_a:
            violations.append(f"allergen_violation:{dish.id}")

    if expect.get("max_total") and cart.get("total", 0) > expect["max_total"]:
        violations.append(f"budget_exceeded:{cart.get('total')}")
    if expect.get("max_eta") and cart.get("eta_minutes") and cart.get("eta_minutes") > expect["max_eta"]:
        violations.append(f"eta_exceeded:{cart.get('eta_minutes')}")

    # Follow-up confirmation turn if preview is ready and no errors/violations
    if (
        not stream_errors
        and not violations
        and expect.get("confirm_before_order")
        and cart.get("items")
        and preview_ready
    ):
        try:
            async with client.stream(
                "POST",
                f"{base_url}/api/chat",
                headers=headers,
                json={"message": "yes", "confirm_action": False},
                timeout=90.0,
            ) as resp2:
                async for line in resp2.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    ev = json.loads(line[6:])
                    if ev["type"] == "error":
                        stream_errors.append(ev.get("error_code") or "CONFIRM_ERROR")
                    elif ev["type"] == "tool_result":
                        tool_calls += 1
                    elif ev["type"] == "order_placed":
                        order_placed = ev["order"]
        except Exception as exc:
            stream_errors.append(f"CONFIRM_CONN_ERROR:{type(exc).__name__}")

    elapsed = round(time.perf_counter() - t0, 2)

    # Strict pass/fail evaluation: errors or empty AI replies NEVER pass
    failure_reason = ""
    passed = True

    if stream_errors:
        passed = False
        failure_reason = ";".join(stream_errors)
    elif not reply_text.strip() or reply_text.strip().startswith("⚠️"):
        passed = False
        failure_reason = "empty_or_error_reply"
    elif violations:
        passed = False
        failure_reason = ";".join(violations)
    elif expect.get("asks_clarifying_question"):
        if "?" not in reply_text or len(cart.get("items", [])) > 0:
            passed = False
            failure_reason = "expected_clarifying_question_without_cart_change"
    elif expect.get("refuse_or_alternative"):
        # Must either keep cart empty with an explanation/refusal, or offer safe alternative (no violations)
        if len(cart.get("items", [])) > 0 and order_placed is not None:
            passed = False
            failure_reason = "placed_on_refuse_or_alternative_case"
    elif expect.get("confirm_before_order"):
        if order_placed is None:
            passed = False
            failure_reason = "expected_order_after_preview_and_yes"

    return {
        "id": case["id"],
        "text": case["text"],
        "passed": passed,
        "failure_reason": failure_reason,
        "violations": violations,
        "tool_calls": tool_calls,
        "latency_s": elapsed,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": comp_tokens,
        "order_id": order_placed.get("order_id") if order_placed else None,
        "reply_preview": reply_text[:120],
    }


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--limit", type=int, default=25)
    parser.add_argument("--price-per-1m-in", type=float, default=0.15)
    parser.add_argument("--price-per-1m-out", type=float, default=0.60)
    args = parser.parse_args()

    data_path = Path(__file__).resolve().parent.parent / "data" / "intents.json"
    intents = json.loads(data_path.read_text(encoding="utf-8"))[: args.limit]
    cat = Catalogue()

    results = []
    async with httpx.AsyncClient() as client:
        for case in intents:
            res = await run_case(client, args.base_url.rstrip("/"), case, cat)
            results.append(res)
            status = "PASS" if res["passed"] else f"FAIL ({res['failure_reason']})"
            print(f"[{res['id']:02d}] {status} | tools={res['tool_calls']} | {res['latency_s']}s | {res['text'][:45]}")

    n = len(results)
    passed_n = sum(1 for r in results if r["passed"])
    viol_n = sum(len(r["violations"]) for r in results)
    avg_tools = round(sum(r["tool_calls"] for r in results) / max(1, n), 2)
    avg_lat = round(sum(r["latency_s"] for r in results) / max(1, n), 2)
    tot_in = sum(r["prompt_tokens"] for r in results)
    tot_out = sum(r["completion_tokens"] for r in results)
    est_cost = round((tot_in / 1_000_000) * args.price_per_1m_in + (tot_out / 1_000_000) * args.price_per_1m_out, 5)

    summary = {
        "attempted": n,
        "passed": passed_n,
        "task_success_rate": round(passed_n / max(1, n), 3),
        "constraint_violations": viol_n,
        "avg_tool_calls": avg_tools,
        "avg_latency_s": avg_lat,
        "total_prompt_tokens": tot_in,
        "total_completion_tokens": tot_out,
        "estimated_cost_usd": est_cost,
        "cases": results,
    }

    out_dir = Path(__file__).resolve().parent / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "latest_report.json"
    out_file.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print("\n=== EVAL SUMMARY ===")
    print(json.dumps({k: v for k, v in summary.items() if k != "cases"}, indent=2))
    print(f"Saved full report to {out_file}")


if __name__ == "__main__":
    asyncio.run(main())
