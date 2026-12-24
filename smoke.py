import asyncio, httpx, os
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

base = os.getenv("URL", "http://127.0.0.1:8000")


def headers():
    t = httpx.post(
        base + "/api/eval/token",
        json=dict(city="Bengaluru", diet="veg", allergens=["peanut"], budget=5000),
    ).json()["token"]
    return {"Authorization": "Bearer " + t}


async def test():
    assert httpx.post(base + "/mcp").status_code == 401
    async with httpx.AsyncClient(headers=headers()) as h, streamable_http_client(
        base + "/mcp", http_client=h
    ) as (r, w, _), ClientSession(r, w) as client:
        await client.initialize()
        tools = (await client.list_tools()).tools
        assert len(tools) == 8 and all(x.outputSchema for x in tools)

        async def call(name, **args):
            result = await client.call_tool(name, args)
            assert not result.isError, result
            return result.structuredContent

        assert not (await call("add_to_cart", dish_id="D0002"))["ok"]
        assert (await call("get_menu", restaurant_id="R001"))["dishes"]
        assert (await call("add_to_cart", dish_id="D0001", quantity=6))["total"] == 2058
        old = (await call("preview_order"))["confirmation_id"]
        await call("add_to_cart", dish_id="D0001")
        assert not (await call("place_order", confirmation_id=old))["ok"]
        key = (await call("preview_order"))["confirmation_id"]
        assert not httpx.post(
            base + "/api/tools/place_order",
            headers=headers(),
            json=dict(confirmation_id=key),
        ).json()["ok"]
        assert (
            await call("place_order", confirmation_id=key, confirm_high_value=True)
        )["requires_extra_confirmation"]
        out = await call("place_order", confirmation_id=key, confirm_high_value=True)
        assert out["status"] == "PLACED"
        assert not (await call("place_order", confirmation_id=key))["ok"]
        assert (await call("cancel_order", order_id=out["order_id"]))[
            "status"
        ] == "CANCELLED"
        print("MCP checks passed")


asyncio.run(test())
