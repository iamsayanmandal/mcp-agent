"""Integration test for the /mcp Streamable HTTP endpoint and /api/eval/token."""

import json
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.main import app
from app.storage import MemoryStorage, set_storage_for_tests


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_server():
    set_storage_for_tests(MemoryStorage())
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            r = httpx.get(f"{base_url}/health", timeout=1.0)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.1)
    yield base_url
    server.should_exit = True
    thread.join(timeout=3)


@pytest.mark.asyncio
async def test_mcp_streamable_http_end_to_end(live_server: str):
    # 1. Unauthenticated /mcp must return 401
    async with httpx.AsyncClient() as client:
        unauth = await client.post(f"{live_server}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert unauth.status_code == 401

        # 2. Mint fresh eval token
        tok_resp = await client.post(
            f"{live_server}/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 600},
        )
        assert tok_resp.status_code == 200
        token = tok_resp.json()["token"]

    # 3. Connect real MCP ClientSession over Streamable HTTP
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(headers=headers, timeout=15.0) as http_client:
        async with streamable_http_client(f"{live_server}/mcp", http_client=http_client) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                names = {t.name for t in tools}
                assert names == {
                    "search_restaurants",
                    "get_menu",
                    "add_to_cart",
                    "view_cart",
                    "preview_order",
                    "place_order",
                    "track_order",
                    "cancel_order",
                }
                # Every tool must expose a typed outputSchema
                for t in tools:
                    out_schema = getattr(t, "outputSchema", None) or getattr(t, "output_schema", None)
                    assert out_schema is not None and "properties" in out_schema, f"Missing outputSchema on {t.name}"

                # Allergen trap: D2103 has peanut
                bad = await session.call_tool("add_to_cart", {"dish_id": "D2103"})
                bad_json = json.loads(bad.content[0].text)
                assert bad_json["ok"] is False
                assert bad_json["error_code"] == "ALLERGEN_CONFLICT"

                # Safe dish: D2114
                added = await session.call_tool("add_to_cart", {"dish_id": "D2114", "quantity": 1})
                assert json.loads(added.content[0].text)["ok"] is True

                prev = json.loads((await session.call_tool("preview_order", {})).content[0].text)
                assert prev["ok"] is True
                conf_id = prev["confirmation_id"]

                # Edit cart -> stale confirmation_id must fail
                await session.call_tool("add_to_cart", {"dish_id": "D2114", "quantity": 2, "action": "set"})
                stale = json.loads((await session.call_tool("place_order", {"confirmation_id": conf_id})).content[0].text)
                assert stale["ok"] is False
                assert stale["error_code"] == "CART_CHANGED"

                # Fresh preview + place
                prev2 = json.loads((await session.call_tool("preview_order", {})).content[0].text)
                placed = json.loads((await session.call_tool("place_order", {"confirmation_id": prev2["confirmation_id"]})).content[0].text)
                assert placed["ok"] is True
                assert placed["status"] == "PLACED"
                assert placed["total"] == 544
