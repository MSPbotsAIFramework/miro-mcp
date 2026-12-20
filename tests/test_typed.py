from unittest.mock import AsyncMock, call
import json
import pytest
from mcp.server.fastmcp import FastMCP
from miro_mcp.tools.typed_items import register, KINDS


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_scope(kind):
    client = AsyncMock()
    mcp = FastMCP("test")
    register(mcp, lambda: client)
    args = {"board_id": "a1=", "item_id": "32"}

    async def run(params):
        blocks, _ = await mcp.call_tool("miro_get_" + kind, params)
        return json.loads(blocks[0].text)

    for key in args:
        assert (await run({**args, key: ".."}))["error"]["code"] == "invalid_argument"
    client.get.assert_not_called()
    client.get.return_value = {"id": "32", "type": "other"}
    assert (await run(args))["error"]["code"] == "not_found"
    assert client.get.await_count == 1
    client.reset_mock()
    visible = {"id": "32", "type": kind, "createdAt": "ts"}
    client.get.side_effect = [visible, {**visible, "modifiedAt": "other", "data": "hidden"}]
    assert await run(args) == visible
    assert client.get.await_args_list == [
        call("/boards/a1=/items/32"),
        call(f"/boards/a1=/{kind}s/32"),
    ]
