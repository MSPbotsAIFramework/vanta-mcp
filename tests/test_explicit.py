# Copyright 2026 MSPbots.ai
# SPDX-License-Identifier: Apache-2.0
"""Generated tools shipped switched off, over HTTP as a gateway or the Context Engine calls this server.

Offline: httpx.AsyncClient.send is replaced, so no request leaves the process.
"""
import json

import httpx
import pytest
from starlette.testclient import TestClient

from vanta_mcp.__main__ import build_app
from vanta_mcp.config import Settings
from vanta_mcp.server import create_mcp_server
from vanta_mcp.tools import explicit
from vanta_mcp.tools.generated_ops import OPS

OPEN = {explicit.HEADER: "1"}
AUTH = {"X-Vanta-Client-Id": "cid", "X-Vanta-Client-Secret": "csecret"}
CLASSES = ("write", "high_risk", "restricted_read")


def _read_ops():
    return [op for op in OPS if op["cls"] == "read"]


def _simple(op):
    return not any(p.get("req") for p in op["params"]) and not (op.get("body") and op["body"].get("req"))


@pytest.fixture
def rpc(monkeypatch):
    sent = []

    async def send(client, request, **kw):
        sent.append(request)
        return httpx.Response(200, json={"data": [], "items": [], "ok": True, "access_token": "tok", "token_type": "Bearer", "expires_in": 3600}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    clients = []

    def make(grant):
        client = TestClient(build_app(create_mcp_server(Settings(), check_grant=grant), Settings()))
        client.__enter__()
        clients.append(client)

        def call(method, params=None, headers=None):
            r = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                headers={"Accept": "application/json, text/event-stream", **AUTH, **(headers or {})},
            )
            assert r.status_code == 200, r.text
            body = r.text
            if r.headers.get("content-type", "").startswith("text/event-stream"):
                body = next(line[5:] for line in body.splitlines() if line.startswith("data:"))
            return json.loads(body)["result"]

        call.sent = sent
        return call

    make.sent = sent
    yield make
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def gated(rpc):
    return rpc(explicit.opened)


def tools(result):
    return {t["name"]: t for t in result["tools"]}


def test_listing_without_the_header_is_unchanged(rpc, gated):
    plain = tools(rpc(None)("tools/list"))
    assert tools(gated("tools/list")) == plain
    assert not set(plain) & {op["name"] for op in _read_ops()}


def test_listed_only_with_the_header(gated):
    before = tools(gated("tools/list"))
    after = tools(gated("tools/list", headers=OPEN))
    new = set(after) - set(before)
    assert new == {op["name"] for op in OPS} and new
    assert all(after[n]["_meta"][explicit.MARK] is True for n in new)
    assert {n: after[n] for n in before} == before
    assert set(tools(gated("tools/list"))) == set(before)


def test_refused_without_the_header_and_nothing_sent(gated):
    for op in _read_ops()[:5]:
        refused = gated("tools/call", {"name": op["name"], "arguments": {}})
        assert refused["isError"] and "Unknown tool" in refused["content"][0]["text"]
    assert not gated.sent


def test_runs_with_the_header(gated):
    op = next((o for o in _read_ops() if _simple(o)), None)
    assert op is not None
    result = gated("tools/call", {"name": op["name"], "arguments": {}}, OPEN)
    assert not result.get("isError"), result
    # the vendor read is the last request (an OAuth token exchange may precede it)
    assert gated.sent and gated.sent[-1].method == op["method"]


@pytest.mark.parametrize("cls", CLASSES)
def test_every_class_is_hidden_without_the_header_and_listed_with_it(gated, cls):
    names = {op["name"] for op in OPS if op["cls"] == cls}
    assert names
    assert not names & set(tools(gated("tools/list")))
    listed = tools(gated("tools/list", headers=OPEN))
    assert names <= set(listed)
    assert all(listed[n]["_meta"][explicit.MARK] is True for n in names)
    for name in sorted(names)[:5]:
        result = gated("tools/call", {"name": name, "arguments": {}})
        assert result["isError"] and "Unknown tool" in result["content"][0]["text"]
    assert not gated.sent


def test_production_entry_passes_explicit_opened(monkeypatch):
    from vanta_mcp import __main__ as entry

    seen = {}
    monkeypatch.setattr(entry, "create_mcp_server", lambda settings, check_grant=None: seen.setdefault("grant", check_grant))
    monkeypatch.setattr(entry, "build_app", lambda mcp, settings: None)
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: None)
    entry.main()
    assert seen["grant"] is explicit.opened
