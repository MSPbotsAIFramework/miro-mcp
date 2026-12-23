"""Review rules for the generated tools: plain reads only, withheld data stays out, paging, write-once results."""
import asyncio
import json
import re

import httpx
import pytest
from starlette.testclient import TestClient

from miro_mcp import api_client
from miro_mcp.api_client import GeneratedClient, MiroClient, MiroError
from miro_mcp.config import Settings
from miro_mcp.server import create_mcp_server
from miro_mcp import __main__ as entry
from miro_mcp.tools import explicit, generated as G, generated_review as R
from miro_mcp.tools.generated_ops import OPS

HEADERS = {"X-Miro-Access-Token": "t"}
OPEN = {explicit.HEADER: "1"}
BY = {o["name"]: o for o in OPS if o["name"] not in G.NEVER_SERVED}
READS = [o for o in OPS if o["cls"] == "read"]
DELETES = [o for o in OPS if o["method"] == "DELETE"]


def _decode(r):
    assert r.status_code == 200, r.text
    if r.headers.get("content-type", "").startswith("text/event-stream"):
        data = [ln[5:].strip() for ln in r.text.splitlines() if ln.startswith("data:")]
        return json.loads(data[-1])["result"]
    return r.json()["result"]


@pytest.fixture
def rpc(monkeypatch):
    sent, state = [], {"body": {"data": []}, "status": 200}

    async def send(client, request, **kw):
        sent.append(request)
        return httpx.Response(state["status"], json=state["body"], request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    settings = Settings(auth_mode="gateway", _env_file=None)
    with TestClient(entry._build_http_app(create_mcp_server(settings, check_grant=explicit.opened), settings)) as client:

        def call(method, params=None, headers=None):
            r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                            headers={"Accept": "application/json, text/event-stream", **HEADERS, **(headers or {})})
            return _decode(r)

        def tool(name, args=None):
            res = call("tools/call", {"name": name, "arguments": args or {}}, OPEN)
            return json.loads(res["content"][0]["text"])

        call.sent, call.state, call.tool = sent, state, tool
        yield call


def test_every_class_is_registered_behind_the_header(rpc):
    plain = {t["name"] for t in rpc("tools/list")["tools"]}
    opened = {t["name"] for t in rpc("tools/list", headers=OPEN)["tools"]}
    assert opened - plain == set(BY)
    assert not G.NEVER_SERVED & opened
    assert {o["cls"] for o in OPS} == {"read", "restricted_read", "write", "high_risk"}
    assert all(o["method"] == "GET" for o in READS)


def test_new_tools_are_hidden_and_refused_without_the_header(rpc):
    assert not ({t["name"] for t in rpc("tools/list")["tools"]} & set(BY))
    res = rpc("tools/call", {"name": READS[0]["name"], "arguments": {}})
    assert res["isError"] and "Unknown tool" in res["content"][0]["text"]
    assert not rpc.sent


def test_every_registered_tool_is_marked_and_untested(rpc):
    for t in rpc("tools/list", headers=OPEN)["tools"]:
        if t["name"] in BY:
            assert t["_meta"]["requiresExplicitGrant"] is True
            assert "[not yet tested with a live account]" in t["description"]
            assert t["annotations"]["readOnlyHint"] is (BY[t["name"]]["cls"] in ("read", "restricted_read"))


def test_no_confirm_parameter_and_clean_descriptions():
    for o in OPS:
        assert all(p["py"] != "confirm" for p in o["params"])
        for text in [o["summary"]] + [p["desc"] for p in o["params"]]:
            assert text and not re.search(r"<[a-z/]|&[a-z]+;|Use this to|…", text), (o["name"], text)


def test_gaps_in_the_spec_are_filled():
    assert {"miro_exp_get_items", "miro_exp_create_mindmap_nodes", "miro_exp_delete_code_widget_item",
            "miro_exp_enterprise_get_ai_interaction_logs"} <= set(BY)
    assert BY["miro_exp_get_mindmap_nodes"]["params"][0]["py"] == "board_id"
    assert BY["miro_exp_get_code_widget_items"]["cls"] == "restricted_read"
    assert BY["miro_exp_enterprise_get_ai_interaction_logs"]["cls"] == "restricted_read"
    assert all(o["cls"] == "high_risk" for o in DELETES)


@pytest.mark.parametrize("o", DELETES, ids=lambda o: o["name"])
def test_delete_descriptions_say_what_happens(o):
    assert re.search(r"delet|remov|restor|ungroup|clos", o["summary"], re.IGNORECASE)


DROPPED = [
    "email", "emailAddress", "email_list", "attendee_email", "phone", "phoneNumber", "mobile", "username", "userName", "user-name",
    "user name", "login", "command", "script", "log", "trace", "requestBody", "request-body", "automationParams", "uri_params",
    "publishedId", "reportAccess", "report access", "viewLink", "link", "imageUrl", "documentUrl", "url", "externalLink",
    "customFields", "custom-field", "custom field", "fields", "accessToken", "access-token", "apiKey", "api key", "password",
    "secret", "price", "cost", "margin", "revenue", "budget", "hourlyRate", "commentCount", "ticket_count",
]
KEPT = ["id", "type", "title", "content", "name", "description", "shape", "createdAt", "modifiedBy", "costCentre", "cost_center",
        "currency", "taxRate", "exchangeRate", "position", "geometry", "style", "parent", "cursor", "size", "limit",
        "offset", "context", "teamAccess", "inviteToAccountAndBoardLinksAccess", "account"]


def _keys(o):
    if isinstance(o, dict):
        for k, v in o.items():
            yield k
            yield from _keys(v)
    elif isinstance(o, list):
        for v in o:
            yield from _keys(v)


@pytest.mark.parametrize("key", DROPPED)
def test_withheld_key_shapes_are_dropped(key):
    row = {"id": "1", key: "x", "nested": [{"id": "2", key: "y", "deep": {key: 1}}], "pairs": [{"name": key, "value": "z", "id": "3"}]}
    out = json.loads(G.render(row))
    assert key not in set(_keys(out)) - {"name"}, out
    assert out["pairs"] == [{"name": key, "id": "3"}]


@pytest.mark.parametrize("key", KEPT)
def test_ordinary_keys_are_kept(key):
    assert json.loads(G.render({key: "x"})) == {key: "x"}


def test_reads_offer_no_withheld_parameter():
    pat = re.compile(R.DROP_PATTERN, re.IGNORECASE)
    for o in READS:
        for p in o["params"]:
            assert not pat.search(p["py"]) or p["py"] in ("cursor", "uri"), (o["name"], p["py"])


def test_default_page_size_is_sent_and_cursor_hint_given(rpc):
    rpc.state["body"] = {"data": [{"id": "1"}], "cursor": "abc", "limit": 50, "size": 1, "total": 90}
    out = rpc.tool("miro_get_items", {"board_id": "b1"})
    assert rpc.sent[-1].url.params["limit"] == "50"
    assert "cursor=abc" in out["next"] and out["data"] == [{"id": "1"}]


def test_offset_hint_and_last_page(rpc):
    rpc.state["body"] = {"data": [{"id": str(i)} for i in range(50)], "total": 120, "offset": 0, "limit": 50, "size": 50}
    out = rpc.tool("miro_get_boards", {})
    assert "offset=50" in out["next"]
    rpc.state["body"] = {"data": [{"id": "x"}], "total": 51, "offset": 50, "limit": 50, "size": 1}
    assert "next" not in rpc.tool("miro_get_boards", {"offset": 50})


@pytest.mark.parametrize("limit", [0, 51, 1000, -1])
def test_bad_page_size_refused_before_any_request(rpc, limit):
    out = rpc.tool("miro_get_boards", {"limit": limit})
    assert out["error"]["code"] == "invalid_argument"
    assert not rpc.sent


def test_oversized_page_is_cut_and_says_how_to_continue(rpc):
    rows = [{"id": str(i), "title": "x" * 500} for i in range(50)]
    rpc.state["body"] = {"data": rows, "total": 200, "offset": 0}
    out = rpc.tool("miro_get_boards", {})
    assert out["truncated"] is True and len(out["data"]) < 50
    assert f"offset={len(out['data'])}" in out["next"]


def test_list_without_upstream_paging_is_sliced_locally(rpc):
    rpc.state["body"] = {"tags": [{"id": str(i)} for i in range(5)]}
    out = rpc.tool("miro_get_tags_from_item", {"board_id": "b", "item_id": "i", "limit": 2})
    assert [t["id"] for t in out["tags"]] == ["0", "1"] and "offset=2" in out["next"]
    assert "limit" not in rpc.sent[-1].url.params
    out = rpc.tool("miro_get_tags_from_item", {"board_id": "b", "item_id": "i", "limit": 2, "offset": 4})
    assert [t["id"] for t in out["tags"]] == ["4"] and "next" not in out


def test_withheld_fields_never_reach_the_caller(rpc):
    rpc.state["body"] = {"id": "b", "name": "n", "viewLink": "https://miro.com/x", "picture": {"imageURL": "u"},
                         "customFields": [{"name": "a", "value": "b"}], "owner": {"id": "1", "email": "a@b.c"}}
    out = rpc.tool("miro_get_specific_board", {"board_id": "b"})
    assert out == {"id": "b", "name": "n", "owner": {"id": "1"}}


# ---- write-once -------------------------------------------------------------------------------------------------

def _patch(monkeypatch, responses):
    seen = []

    async def send(client, request, **kw):
        seen.append((request, kw))
        r = responses[min(len(seen) - 1, len(responses) - 1)]
        if isinstance(r, Exception):
            raise r
        return r(request) if callable(r) else httpx.Response(r, json={"message": "boom"} if r >= 400 else {"id": "1"}, request=request)

    async def nosleep(_):
        return None

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(api_client.asyncio, "sleep", nosleep)
    return seen


def _write(method="POST", path="/v2/boards"):
    return GeneratedClient(MiroClient("tok")).request(method, path, json_body={"name": "x"})


@pytest.mark.parametrize("status", [500, 502, 503, 408])
def test_unclear_write_result_says_it_may_have_run(monkeypatch, status):
    seen = _patch(monkeypatch, [status, 200])
    with pytest.raises(MiroError) as e:
        asyncio.run(_write())
    assert len(seen) == 1 and e.value.refused is False
    env = json.loads(e.value.to_envelope())["error"]
    assert "may have been made" in env["message"] and env["retryable"] is False


def test_429_on_a_write_says_not_executed_and_is_retryable(monkeypatch):
    seen = _patch(monkeypatch, [429, 200])
    with pytest.raises(MiroError) as e:
        asyncio.run(_write())
    assert len(seen) == 1 and e.value.refused is True
    env = json.loads(e.value.to_envelope())["error"]
    assert "Not executed" in env["message"] and env["retryable"] is True


def test_network_error_on_a_write_is_not_retried(monkeypatch):
    seen = _patch(monkeypatch, [httpx.ReadTimeout("t"), 200])
    with pytest.raises(MiroError) as e:
        asyncio.run(_write("PATCH", "/v2/boards/b"))
    assert len(seen) == 1 and e.value.refused is False and e.value.status_code == 0


def test_write_does_not_follow_a_redirect(monkeypatch):
    seen = _patch(monkeypatch, [lambda req: httpx.Response(302, headers={"location": "https://evil.example/x"}, request=req), 200])
    with pytest.raises(MiroError) as e:
        asyncio.run(_write())
    assert len(seen) == 1 and seen[0][1].get("follow_redirects") is False
    assert "redirect" in e.value.message and e.value.refused is False


@pytest.mark.parametrize("make", [lambda req: httpx.Response(200, content=b"", request=req),
                                  lambda req: httpx.Response(201, content=b"  ", request=req)])
def test_empty_write_answer_is_unclear(monkeypatch, make):
    _patch(monkeypatch, [make])
    with pytest.raises(MiroError) as e:
        asyncio.run(_write())
    assert "empty response" in e.value.message and e.value.refused is False


def test_204_delete_is_success(monkeypatch):
    _patch(monkeypatch, [lambda req: httpx.Response(204, request=req)])
    assert asyncio.run(_write("DELETE", "/v2/boards/b")) is None


def test_4xx_on_a_write_gives_the_vendors_reason(monkeypatch):
    _patch(monkeypatch, [lambda req: httpx.Response(400, json={"message": "title is too long"}, request=req)])
    with pytest.raises(MiroError) as e:
        asyncio.run(_write())
    assert e.value.message == "title is too long" and e.value.refused is None


def test_write_tools_report_through_the_envelope(monkeypatch):
    from mcp.server.fastmcp import FastMCP

    app = FastMCP("t")
    G.register(app, lambda: GeneratedClient(MiroClient("tok")), check_grant=lambda n: True, guard=R.guard, shape=R.shape,
               served=("write", "high_risk"))

    async def run(status):
        _patch(monkeypatch, [status])
        res = await app.call_tool("miro_create_board_v2", {"body": {"name": "x"}})
        content = res[0] if isinstance(res, tuple) else res
        return json.loads(content[0].text)["error"]

    e = asyncio.run(run(503))
    assert "may already have been carried out" in e["message"] and e["retryable"] is False
    e = asyncio.run(run(429))
    assert "Not carried out" in e["message"] and e["retryable"] is True
    e = asyncio.run(run(400))
    assert "boom" in e["message"] and e["retryable"] is False


def test_secret_tool_returns_its_link_in_plain_text_and_others_withhold_it(rpc):
    name = "miro_enterprise_create_board_export_task_export_link"
    assert name in G.SECRET_TOOLS and BY[name]["cls"] == "high_risk"
    rpc.state["body"] = {"exportLink": "https://example.test/dl?token=abc123", "status": "SUCCESS"}
    out = json.dumps(rpc.tool(name, {"org_id": "o", "job_id": "j", "task_id": "t"}))
    assert "abc123" in out
    job = next(o for o in OPS if o["name"].startswith("miro_enterprise_") and "export_job" in o["name"] and o["method"] == "GET")
    args = {p["py"]: "x" for p in job["params"] if p["req"]}
    rpc.state["body"] = {"id": "j", "exportLink": "https://example.test/dl?token=abc123", "link": "https://example.test/dl?token=abc123"}
    assert "abc123" not in json.dumps(rpc.tool(job["name"], args))


def test_totals_photos_and_links_are_withheld_and_scim_list_sends_no_limit(rpc):
    rpc.state["body"] = {"total": 5, "totalResults": 5, "Resources": [{"id": "1", "photos": [{"value": "https://i/x.png"}],
                                                                       "meta": {"location": "https://miro.com/u/1"}}]}
    out = json.dumps(rpc.tool("miro_scim_list_users"))
    assert "total" not in out and "photos" not in out and "location" not in out
    assert "limit" not in str(rpc.sent[-1].url) and "count=50" in str(rpc.sent[-1].url)


def test_group_delete_and_copy_board_are_described_and_annotated_right():
    assert "group itself" in BY["miro_enterprise_delete_group"]["summary"]
    assert "Removes the link only" not in BY["miro_enterprise_delete_group"]["summary"]
    assert "new board" in BY["miro_copy_board"]["summary"]


def test_copy_board_is_an_additive_write():
    ann = G._ann(BY["miro_copy_board"])
    assert BY["miro_copy_board"]["cls"] == "write" and not ann.destructiveHint and not ann.idempotentHint


def test_old_write_non_json_200_is_unknown_outcome(monkeypatch):
    _patch(monkeypatch, [lambda req: httpx.Response(200, text="<html>ok</html>", request=req)])
    with pytest.raises(MiroError) as e:
        asyncio.run(MiroClient("tok").post("/boards", {"name": "x"}))
    env = json.loads(e.value.to_envelope())["error"]
    assert "may have been made" in env["message"] and env["retryable"] is False


def test_secret_tool_returns_a_long_link_whole(rpc):
    name = "miro_enterprise_create_board_export_task_export_link"
    link = "https://example.test/dl?sig=" + "A" * 2500
    rpc.state["body"] = {"exportLink": link, "status": "SUCCESS"}
    out = rpc.tool(name, {"org_id": "o", "job_id": "j", "task_id": "t"})
    assert link in json.dumps(out)
