"""The MCP server over HTTP, as a client reaches it."""
import json


from test_api import api  # noqa: F401  (fixture: app with one 333 bus and an API key)

HEADERS = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}


def rpc(client, headers, method, params=None):
    return client.post("/mcp", headers=HEADERS | headers,
                       json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


def call(client, bearer, name, args):
    result = rpc(client, bearer, "tools/call", {"name": name, "arguments": args}).json()["result"]
    return result, result["content"][0]["text"]


def test_needs_an_api_key(api):
    client, _, _ = api
    r = rpc(client, {}, "tools/list")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert rpc(client, {"Authorization": "Bearer tfr_wrong"}, "tools/list").status_code == 401
    assert client.get("/mcp").status_code == 401


def test_a_client_can_connect_and_list_tools(api):
    client, bearer, _ = api
    r = rpc(client, bearer, "initialize", {
        "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    assert r.json()["result"]["serverInfo"]["name"] == "tfnsw-live-transport"
    tools = rpc(client, bearer, "tools/list").json()["result"]["tools"]
    assert {t["name"] for t in tools} == {"find_vehicles", "list_routes"}


def test_tools_answer_from_the_fleet(api):
    client, bearer, _ = api
    result, text = call(client, bearer, "find_vehicles", {"route": "333"})
    assert not result.get("isError")
    assert [v["vehicle_id"] for v in json.loads(text)["vehicles"]] == ["a"]
    _, text = call(client, bearer, "list_routes", {})
    assert [r["route"] for r in json.loads(text)["routes"]] == ["333"]


def test_public_host_name_is_accepted(api):
    client, bearer, _ = api
    assert rpc(client, bearer | {"Host": "recorder.example.com"}, "tools/list").status_code == 200


def test_bad_requests_are_tool_errors_that_say_why(api):
    client, bearer, _ = api
    for args, word in (({"city": "nowhere"}, "nowhere"), ({"limit": 0}, "limit"), ({"max_age_s": 601}, "max_age_s")):
        result, text = call(client, bearer, "find_vehicles", args)
        assert result["isError"] is True and word in text


def test_shares_the_rate_limit_with_the_rest_api(api):
    client, bearer, _ = api
    statuses = [client.get("/api/v1/sydney/routes", headers=bearer).status_code for _ in range(120)]
    assert set(statuses) == {200}
    r = rpc(client, bearer, "tools/list")
    assert r.status_code == 429 and 0 < int(r.headers["retry-after"]) <= 60


def test_a_blank_filter_is_an_error_not_an_empty_answer(api):
    """Agents often send "" for a filter they do not mean to use."""
    client, bearer, _ = api
    for name in ("route", "trip", "vehicle", "mode"):
        result, text = call(client, bearer, "find_vehicles", {"route": "333", name: " "})
        assert result["isError"] is True and name in text and "leave it out" in text
    result, text = call(client, bearer, "list_routes", {"mode": ""})
    assert result["isError"] is True and "leave it out" in text
