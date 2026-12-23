"""Behaviour that is specific to the Vanta generated tools: writes sent once, files, links that act as secrets.

Offline: httpx.AsyncClient.send is replaced, so no request leaves the process.
"""
import base64
import json
import logging

import httpx
import pytest
from mcp.server.fastmcp import FastMCP

from vanta_mcp.config import Settings
from vanta_mcp.generated_client import GeneratedClient, MAX_DOWNLOAD_BYTES
from vanta_mcp.tools import generated as G
from vanta_mcp.tools import generated_notes as N
from vanta_mcp.tools.generated_ops import OPS

BY = {o["name"]: o for o in OPS}
APP = FastMCP("t")
G.register(APP, lambda: GeneratedClient(("cid", "csecret"), Settings()), check_grant=lambda n: True, shape=N.shape)
FILE = {"filename": "a.pdf", "content_base64": base64.b64encode(b"%PDF-1.4 data").decode()}


def _text(res):
    content = getattr(res, "content", None) or (res[0] if isinstance(res, tuple) else res)
    return "\n".join(getattr(c, "text", str(c)) for c in content)


@pytest.fixture
def net(monkeypatch):
    """net.reply = list of responses / exceptions for the API calls (token calls always succeed)."""
    state = type("S", (), {"sent": [], "reply": [], "token_status": 200})()

    async def send(client, request, **kw):
        await request.aread()
        if request.url.path.endswith("/oauth/token"):
            if state.token_status != 200:
                return httpx.Response(state.token_status, json={}, request=request)
            return httpx.Response(200, json={"access_token": "TOKEN-123", "expires_in": 3600}, request=request)
        state.sent.append(request)
        r = state.reply.pop(0) if len(state.reply) > 1 else state.reply[0]
        if isinstance(r, Exception):
            raise r
        return httpx.Response(r[0], request=request, **r[1])

    async def nosleep(*a, **k):
        return None

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr("asyncio.sleep", nosleep)
    return state


async def call(name, **args):
    return _text(await APP.call_tool(name, args))


def err(text):
    return json.loads(text)["error"]


WRITE = "vanta_update_vendor"
WARGS = {"vendor_id": "v1", "body": {"name": "x"}}


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [500, 502, 503, 301, 307, 308])
async def test_write_unknown_outcome_sent_once(net, status):
    net.reply = [(status, {"json": {"message": "x"}, "headers": {"location": "https://api.vanta.com/elsewhere"}})]
    e = err(await call(WRITE, **WARGS))
    assert len(net.sent) == 1
    assert e["retryable"] is False and "may already have been carried out" in e["message"]


@pytest.mark.asyncio
async def test_write_timeout_and_disconnect_unknown(net):
    for exc in (httpx.ReadTimeout("t"), httpx.RemoteProtocolError("closed")):
        net.sent.clear()
        net.reply = [exc]
        e = err(await call(WRITE, **WARGS))
        assert len(net.sent) == 1 and e["retryable"] is False and "may already have been carried out" in e["message"]


@pytest.mark.asyncio
async def test_write_429_not_carried_out_and_not_retried_by_the_server(net):
    net.reply = [(429, {"json": {}})]
    e = err(await call(WRITE, **WARGS))
    assert len(net.sent) == 1
    assert e["retryable"] is True and "Not carried out" in e["message"] and "Nothing was changed" in e["message"]


@pytest.mark.asyncio
async def test_write_4xx_shows_vendor_reason(net):
    net.reply = [(400, {"json": {"message": "name is too long"}})]
    e = err(await call(WRITE, **WARGS))
    assert "name is too long" in e["message"] and e["retryable"] is False and e["http_status"] == 400


@pytest.mark.asyncio
async def test_write_200_not_json_is_unknown(net):
    net.reply = [(200, {"content": b"<html>ok</html>", "headers": {"content-type": "text/html"}})]
    e = err(await call(WRITE, **WARGS))
    assert e["retryable"] is False and "may already have been carried out" in e["message"]


@pytest.mark.asyncio
async def test_write_empty_200_and_json_are_success(net):
    net.reply = [(200, {"content": b""})]
    e = err(await call(WRITE, **WARGS))
    assert e["retryable"] is False and "may already have been carried out" in e["message"]
    quiet = next(o for o in OPS if o["cls"] in ("write", "high_risk") and o.get("empty_ok") and not o["body"] and all(p["loc"] == "path" for p in o["params"]))
    net.reply = [(200, {"content": b""})]
    assert err(await call(quiet["name"], **{p["py"]: "x" for p in quiet["params"]}))["retryable"] is False
    net.reply = [(204, {})]
    assert json.loads(await call(quiet["name"], **{p["py"]: "x" for p in quiet["params"]})) == {"ok": True}
    net.reply = [(204, {})]
    assert json.loads(await call(WRITE, **WARGS)) == {"ok": True}
    net.reply = [(200, {"json": {"id": "v1", "name": "x"}})]
    assert json.loads(await call(WRITE, **WARGS))["id"] == "v1"


@pytest.mark.asyncio
async def test_write_never_follows_redirect(net):
    net.reply = [(307, {"headers": {"location": "https://evil.example/x"}})]
    await call(WRITE, **WARGS)
    assert [r.url.host for r in net.sent] == ["api.vanta.com"]


@pytest.mark.asyncio
async def test_token_failure_on_write_says_nothing_was_sent(net):
    net.token_status = 401
    net.reply = [(200, {"json": {}})]
    e = err(await call(WRITE, **WARGS))
    assert net.sent == [] and "Nothing was sent" in e["message"] and e["retryable"] is False


@pytest.mark.asyncio
async def test_read_is_retried_on_429_and_5xx(net):
    net.reply = [(429, {"json": {}}), (500, {"json": {}}), (200, {"json": {"results": {"data": [{"id": "a"}]}}})]
    out = await call("vanta_list_vendors")
    assert len(net.sent) == 3 and json.loads(out)["results"]["data"][0]["id"] == "a"


@pytest.mark.asyncio
async def test_errors_never_carry_the_token(net, caplog):
    caplog.set_level(logging.DEBUG)
    net.reply = [(403, {"json": {"message": "no"}})]
    out = await call(WRITE, **WARGS)
    assert "TOKEN-123" not in out and "csecret" not in out and "TOKEN-123" not in caplog.text and "csecret" not in caplog.text


# ---- files ----

UPLOADS = [o["name"] for o in OPS if o["body"] and o["body"].get("files")]


def test_every_upload_is_listed():
    assert len(UPLOADS) >= 13 and "vanta_upload_contract" in UPLOADS and "vanta_upload_trust_center_favicon" in UPLOADS


def _upload_args(op):
    a = {p["py"]: "x1" for p in op["params"] if p["req"]}
    body = {k: "v" for k in ("title", "type", "displayName", "isPublic") }
    body.update({f: dict(FILE) for f in op["body"]["files"]})
    a["body"] = body
    return a


@pytest.mark.asyncio
@pytest.mark.parametrize("name", UPLOADS)
async def test_upload_sends_the_file_once(net, name):
    op = BY[name]
    net.reply = [(200, {"json": {"id": "new"}})]
    out = await call(name, **_upload_args(op))
    assert json.loads(out)["id"] == "new" and len(net.sent) == 1
    req = net.sent[0]
    assert req.headers["content-type"].startswith("multipart/form-data")
    assert b'filename="a.pdf"' in req.content and b"%PDF-1.4 data" in req.content


@pytest.mark.asyncio
async def test_bad_file_is_refused_before_anything_is_sent(net):
    op = BY["vanta_upload_contract"]
    net.reply = [(200, {"json": {}})]
    for bad in ({}, {"file": "not-an-object"}, {"file": {"filename": "a.pdf", "content_base64": "!!!"}},
                {"file": {"filename": "a.pdf", "content_base64": ""}},
                {"file": {"filename": "a.pdf", "content_base64": base64.b64encode(b"x" * 5_000_001).decode()}}):
        assert err(await call("vanta_upload_contract", body=bad))["code"] == "invalid_argument"
    assert net.sent == []


@pytest.mark.asyncio
async def test_upload_text_file_and_json_fields(net):
    net.reply = [(200, {"json": {"id": "q"}})]
    await call("vanta_create_file_questionnaire", body={
        "displayName": "Q", "file": {"filename": "q.csv", "text": "a,b"}, "metadata": [{"key": "k", "value": "v"}]})
    c = net.sent[0].content
    assert b"a,b" in c and b'[{"key": "k", "value": "v"}]' in c


@pytest.mark.asyncio
async def test_upload_429_and_5xx_follow_the_write_rules(net):
    args = _upload_args(BY["vanta_upload_contract"])
    net.reply = [(429, {"json": {}})]
    assert err(await call("vanta_upload_contract", **args))["retryable"] is True
    net.reply = [(502, {"json": {}})]
    e = err(await call("vanta_upload_contract", **args))
    assert e["retryable"] is False and "may already have been carried out" in e["message"]


DOWNLOADS = [o["name"] for o in OPS if o.get("download")]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", DOWNLOADS)
async def test_download_returns_whole_file(net, name):
    data = bytes(range(256)) * 20  # 5120 bytes, well past the 600 character string cut
    net.reply = [(200, {"content": data, "headers": {"content-type": "application/pdf", "content-disposition": 'attachment; filename="r.pdf"'}})]
    op = BY[name]
    out = json.loads(await call(name, **{p["py"]: "x1" for p in op["params"] if p["req"]}))
    assert out["filename"] == "r.pdf" and out["size_bytes"] == len(data)
    assert base64.b64decode(out["content_base64"]) == data


@pytest.mark.asyncio
async def test_download_text_and_too_large(net):
    args = {"document_id": "d", "uploaded_file_id": "u"}
    net.reply = [(200, {"content": b"a,b\n1,2\n" * 200, "headers": {"content-type": "text/csv"}})]
    out = json.loads(await call("vanta_get_uploadedfile_media", **args))
    assert out["text"].startswith("a,b\n1,2") and len(out["text"]) == 1600
    net.reply = [(200, {"content": b"z" * (MAX_DOWNLOAD_BYTES + 1), "headers": {"content-type": "application/zip"}})]
    out = json.loads(await call("vanta_get_uploadedfile_media", **args))
    assert "content_base64" not in out and out["size_bytes"] == MAX_DOWNLOAD_BYTES + 1 and "not returned" in out["note"]


@pytest.mark.asyncio
async def test_download_redirect_is_not_followed(net):
    net.reply = [(302, {"headers": {"location": "https://s3.example/x"}})]
    e = err(await call("vanta_get_uploadedfile_media", document_id="d", uploaded_file_id="u"))
    assert "not followed" in e["message"] and all(r.url.host == "api.vanta.com" for r in net.sent)


# ---- presigned links ----

LINK = "https://bucket.s3.example/file?X-Amz-Signature=abc"


def test_secret_tools_are_restricted_or_high_risk_and_say_so():
    assert len(N.SECRET_TOOLS) == 9
    for n in N.SECRET_TOOLS:
        assert BY[n]["cls"] in ("restricted_read", "high_risk"), n
    desc = {t.name: t.description for t in APP._tool_manager.list_tools()}
    for n in N.SECRET_TOOLS:
        assert desc[n].startswith("Returns a password / secret in plain text."), n


@pytest.mark.asyncio
async def test_link_only_in_its_own_tool(net):
    net.reply = [(200, {"json": {"results": {"data": [{"id": "r1", "title": "T", "fileUrl": LINK}]}}})]
    own = await call("vanta_list_knowledge_base_resources")
    assert LINK in own
    net.reply = [(200, {"json": {"id": "r1", "title": "T", "fileUrl": LINK, "downloadUrl": LINK, "companyLogo": LINK}})]
    for name, a in (("vanta_update_document_resource", {"id": "r1", "body": {"title": "T"}}),
                    ("vanta_verify_knowledge_base_resource", {"id": "r1"})):
        out = await call(name, **a)
        assert "X-Amz" not in out and "fileUrl" not in out


@pytest.mark.asyncio
async def test_long_link_is_not_cut_in_its_own_tool(net):
    long = "https://bucket.s3.example/f?sig=" + "a" * 1500
    net.reply = [(200, {"json": {"downloadUrl": long, "status": "done"}})]
    out = json.loads(await call("vanta_get_framework_controls_export", export_id="e1"))
    assert out["downloadUrl"] == long


# ---- registry ----

def test_changing_tools_describe_effects_and_have_no_confirm():
    tools = {t.name: t for t in APP._tool_manager.list_tools()}
    for o in OPS:
        t = tools[o["name"]]
        assert t.meta["requiresExplicitGrant"] is True
        assert "[not yet tested with a live account]" in t.description, o["name"]
        assert "confirm" not in t.parameters["properties"], o["name"]
        if o["cls"] == "restricted_read" and o["name"] not in N.SECRET_TOOLS:
            assert "Sensitive content: returns" in t.description, o["name"]
        if o["cls"] in ("write", "high_risk"):
            assert N.EFFECTS[o["name"]] in t.description
            assert t.annotations.readOnlyHint is False
            if o["method"] == "DELETE":
                assert t.annotations.destructiveHint is True
        else:
            assert t.annotations.readOnlyHint is True




@pytest.mark.asyncio
async def test_media_is_a_file_even_when_json_or_untyped(net):
    args = {"document_id": "d", "uploaded_file_id": "u"}
    doc = json.dumps([{"password": "p" * 900, "n": i} for i in range(60)])
    net.reply = [(200, {"content": doc.encode(), "headers": {"content-type": "application/json"}})]
    out = json.loads(await call("vanta_get_uploadedfile_media", **args))
    assert out["text"] == doc and out["size_bytes"] == len(doc)
    net.reply = [(200, {"content": b"\x00\x01" * 3000})]
    out = json.loads(await call("vanta_get_uploadedfile_media", **args))
    assert base64.b64decode(out["content_base64"]) == b"\x00\x01" * 3000


@pytest.mark.asyncio
async def test_secret_tool_links_and_cursor_are_never_cut(net):
    rows = [{"id": str(i), "url": f"https://b.s3.example/{i}?sig=" + "a" * 1200} for i in range(60)]
    net.reply = [(200, {"json": {"results": {"data": rows, "pageInfo": {"endCursor": "CUR", "hasNextPage": True}}}})]
    out = json.loads(await call("vanta_list_information_request_auditor_files", audit_id="a", request_id="r"))
    assert out["results"]["data"] == rows and out["results"]["pageInfo"]["endCursor"] == "CUR"


@pytest.mark.asyncio
async def test_cut_list_withholds_cursor_and_says_how_to_continue(net):
    rows = [{"id": str(i), "name": "n" * 500} for i in range(80)]
    net.reply = [(200, {"json": {"results": {"data": rows, "pageInfo": {"endCursor": "CUR", "hasNextPage": True}}}})]
    out = json.loads(await call("vanta_list_vendors"))
    k = len(out["results"]["data"])
    assert 0 < k < 80 and "CUR" not in json.dumps(out) and f"page_size={k}" in out["results"]["_truncated"]
    net.reply = [(200, {"json": {"results": {"data": rows[:3], "pageInfo": {"endCursor": "CUR", "hasNextPage": True}}}})]
    assert json.loads(await call("vanta_list_vendors"))["results"]["pageInfo"]["endCursor"] == "CUR"


@pytest.mark.asyncio
async def test_only_declared_file_objects_become_file_parts(net):
    net.reply = [(200, {"json": {"id": "q"}})]
    await call("vanta_create_file_questionnaire", body={"displayName": "Q", "file": dict(FILE), "metadata": {"text": "hi"}})
    c = net.sent[0].content
    assert c.count(b"filename=") == 1 and b'{"text": "hi"}' in c


@pytest.mark.asyncio
async def test_irreversible_writes_are_destructive_and_password_keys_withheld(net):
    tools = {t.name: t for t in APP._tool_manager.list_tools()}
    for n in ("vanta_archive_risk_scenario", "vanta_replace_document_resource_file", "vanta_upload_trust_center_favicon"):
        assert tools[n].annotations.destructiveHint is True
    net.reply = [(200, {"json": {"results": {"data": [{"id": "1", "password": "x", "customFields": [{"label": "Admin Password", "value": "hunter2"}]}]}}})]
    assert "hunter2" not in await call("vanta_list_people") and '"password"' not in await call("vanta_list_people")


@pytest.mark.asyncio
async def test_cut_list_without_paging_params_says_to_narrow(net):
    rows = [{"id": str(i)} for i in range(120)]
    net.reply = [(200, {"json": {"results": {"data": rows}}})]
    out = json.loads(await call("vanta_list_trust_center_faqs", slug_id="s"))
    assert "no paging parameter" in out["results"]["_truncated"] and "page_cursor" not in out["results"]["_truncated"]


@pytest.mark.asyncio
async def test_password_filter_keeps_password_policy_fields_and_html_is_not_echoed(net):
    net.reply = [(200, {"json": {"results": {"data": [{"id": "c", "passwordManager": "x", "passwordMinimumLength": 8, "passwordHash": "h", "password": "p"}]}}})]
    out = await call("vanta_list_people")
    assert "passwordManager" in out and "passwordMinimumLength" in out and "passwordHash" not in out and '"password"' not in out
    net.reply = [(400, {"content": b"Bad gateway <script>alert(1)</script>"})]
    assert "script" not in json.dumps(err(await call(WRITE, **WARGS)))


@pytest.mark.asyncio
async def test_documented_empty_202_is_accepted(net):
    net.reply = [(202, {"content": b""})]
    o = BY["vanta_evaluate_document"]
    assert json.loads(await call(o["name"], **{p["py"]: "x" for p in o["params"]})) == {"ok": True}
