import json
from unittest.mock import AsyncMock, call
import pytest
from mcp.server.fastmcp import FastMCP
from miro_mcp.tools.frame import register
from miro_mcp.api_client import MiroClient

@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ok","empty","none","invalid","frame","wrong_board","bad_page","large",
                                  "row","other","leak","cycle","unknown","dup","child","moved","bad_cursor","mixed"])
async def test_frame(mode):
    mcp = FastMCP("test")
    client = AsyncMock()
    register(mcp, lambda: None if mode == "none" else client)
    args = {"board_id":"a1=", "frame_id":"11", "cursor":"p1"}
    frame = {"id":"11", "type":"frame"}
    item = {"id":"23", "type":"text", "parent":{"id":"11"}, "data":"hidden"}
    row = dict(item)
    page = {"data":[row], "cursor":"p2"}
    if mode=="invalid": args["frame_id"]="../"
    if mode=="frame": frame["type"]="card"
    if mode=="wrong_board": frame["boardId"]="other"
    if mode=="bad_page": page["parent_item_id"]="other"
    if mode=="large": page["data"] *= 11
    if mode=="row": row["id"]="../"
    if mode=="other": row["parent"]={"id":"12"}
    if mode=="leak": row["board_id"]="elsewhere"
    if mode=="cycle": row["id"]="11"
    if mode=="unknown": row["type"]="hidden"
    if mode=="dup": page["data"] *= 2
    if mode=="child": item["id"]="22"
    if mode=="moved": item["parent"]={"id":"12"}
    if mode=="bad_cursor": page["cursor"]="p1"
    if mode=="mixed": item["type"]="card"
    if mode=="empty": page={"data":[]}
    client.frame_get.side_effect = [frame,page,item]
    blocks,_ = await mcp.call_tool("miro_list_frame_item_types", args)
    assert "hidden" not in blocks[0].text
    result = json.loads(blocks[0].text)
    if mode=="ok":
        assert result["items"]==[{"id":"23","type":"text"}] and result["cursor"]=="p2"
        assert client.frame_get.await_args_list == [call("/boards/a1=/items/11"),
            call("/boards/a1=/items",{"parent_item_id":"11","limit":10,"cursor":"p1"}),
            call("/boards/a1=/items/23")]
    elif mode=="empty":
        assert result["items"]==[]
    else:
        assert "error" in result and "items" not in result
        if mode in ("none","invalid"):client.frame_get.assert_not_called()

@pytest.mark.asyncio
async def test_redirect_rejected(monkeypatch):
    import httpx
    calls=[]
    def handle(r):
        calls.append(r.url.host)
        return httpx.Response(302, headers={"location":"https://example.invalid"})
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handle), **kw))
    with pytest.raises(ValueError):
        await MiroClient("mock").frame_get("/boards/a/items/11")
    assert calls == ["api.miro.com"]


@pytest.mark.asyncio
async def test_no_shared_cookie(monkeypatch):
    import httpx
    original = httpx.AsyncClient
    seen = []
    def handle(request):
        seen.append(request.headers.get("cookie"))
        return httpx.Response(200, json={}, headers={"Set-Cookie":"mock=sentinel; Path=/"})
    def new_client(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return original(transport=httpx.MockTransport(handle), **kwargs)
    monkeypatch.setattr(httpx, "AsyncClient", new_client)
    for token in ("first", "second"):
        await MiroClient(token).frame_get("/boards/a/items/11")
    assert seen == [None, None]
