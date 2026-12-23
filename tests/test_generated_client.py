import asyncio

import httpx
import pytest

from miro_mcp import api_client
from miro_mcp.api_client import GeneratedClient, MiroClient, MiroError


def _patch(monkeypatch, statuses):
    seen = []

    async def send(client, request, **kw):
        seen.append(request)
        st = statuses[min(len(seen) - 1, len(statuses) - 1)]
        return httpx.Response(st, json={"ok": True} if st < 400 else {"message": "boom"}, request=request)

    async def nosleep(_):
        return None

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(api_client.asyncio, "sleep", nosleep)
    return seen


def test_paths_are_rooted_at_host_and_headers_passed(monkeypatch):
    seen = _patch(monkeypatch, [200])
    c = GeneratedClient(MiroClient("tok"))
    asyncio.run(c.request("GET", "/v1/oauth-token", headers={"X-Test": "1"}))
    asyncio.run(c.request("GET", "/v2/boards/b1/items", params={"limit": 5, "cursor": None}))
    assert str(seen[0].url) == "https://api.miro.com/v1/oauth-token"
    assert seen[0].headers["x-test"] == "1" and seen[0].headers["authorization"] == "Bearer tok"
    assert str(seen[1].url) == "https://api.miro.com/v2/boards/b1/items?limit=5"


def test_write_is_sent_once_even_after_429_or_5xx(monkeypatch):
    for status in (503, 429):
        seen = _patch(monkeypatch, [status, 200])
        c = GeneratedClient(MiroClient("tok"))
        with pytest.raises(MiroError) as e:
            asyncio.run(c.request("POST", "/v2/boards", json_body={"name": "x"}))
        assert e.value.status_code == status and len(seen) == 1


def test_read_still_retried_on_5xx(monkeypatch):
    seen = _patch(monkeypatch, [503, 200])
    asyncio.run(GeneratedClient(MiroClient("tok")).request("GET", "/v2/boards"))
    assert len(seen) == 2


def test_write_with_non_json_200_is_unknown_but_read_is_unchanged(monkeypatch):
    async def send(client, request, **kw):
        return httpx.Response(200, text="<html>login</html>", headers={"content-type": "text/html"}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    c = GeneratedClient(MiroClient("tok"))
    with pytest.raises(MiroError) as e:
        asyncio.run(c.request("POST", "/v2/boards", json_body={"name": "x"}))
    assert e.value.outcome == "unknown" and "not JSON" in e.value.message
    assert e.value.refused is False
    assert asyncio.run(c.request("GET", "/v2/boards")) == {"raw_response": "<html>login</html>"}
