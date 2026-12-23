"""Adapter for the spec-generated tools (tools/generated.py): one generic request against api.vanta.com.

The OAuth2 client_credentials token is exchanged per call (never cached, same as the hand-written
tools) with the scope the operation needs. Only GET is retried (network errors, 5xx, 429). Any other
method is sent exactly once, redirects are not followed, and the status is reported as it came so the
tool can tell "refused", "not carried out (429)" and "result unknown".
"""

import asyncio
import base64
import json
import mimetypes
import re
from typing import Any

import httpx

from .auth import fetch_access_token
from .client import _MAX_BACKOFF_SECONDS, _MAX_RETRIES, _get_http_client, _retry_delay
from .config import Settings
from .errors import ToolError

MAX_UPLOAD_BYTES = 5_000_000
MAX_DOWNLOAD_BYTES = 1_000_000
_TEXT_TYPES = ("text/", "application/json", "application/xml", "application/yaml", "application/x-yaml", "image/svg+xml", "application/x-pem-file")


class VantaApiError(Exception):
    def __init__(self, status_code: int | None, message: str, *, code: str | None = None, nothing_sent: bool = False):
        self.status_code = status_code
        self._code = code
        self._nothing_sent = nothing_sent
        super().__init__(message)

    def to_envelope(self) -> str:
        """Only for errors raised before anything was sent (token exchange); otherwise the tool words the error."""
        text = f"Nothing was sent to Vanta: {self}" if self._nothing_sent else str(self)
        err = {"code": self._code, "message": text[:400], "retryable": self._code in ("rate_limited", "upstream_error")}
        return json.dumps({"error": err}, ensure_ascii=False)


def _reason(resp: httpx.Response) -> str:
    """The vendor's own explanation of a refusal (short, never the request)."""
    try:
        body = resp.json()
    except ValueError:
        t = (resp.text or "").strip()
        return t[:300] if t and "<" not in t and "html" not in resp.headers.get("content-type", "").lower() else ""
    if isinstance(body, dict):
        for key in ("message", "error", "detail", "errors"):
            v = body.get(key)
            if v:
                return (v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))[:300]
    return ""


def file_part(value: dict[str, Any]) -> tuple[str, bytes, str]:
    """A file given as {"filename", "content_base64" | "text", "content_type"?} -> (filename, bytes, content type)."""
    name = str(value.get("filename") or "upload")
    if value.get("content_base64") is not None:
        raw = base64.b64decode(str(value["content_base64"]), validate=True)
    else:
        raw = str(value.get("text", "")).encode("utf-8")
    if not raw:
        raise ValueError("the file is empty")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError(f"the file is {len(raw)} bytes; the limit is {MAX_UPLOAD_BYTES}")
    ctype = str(value.get("content_type") or mimetypes.guess_type(name)[0] or "application/octet-stream")
    return name, raw, ctype


def is_file_value(v: Any) -> bool:
    return isinstance(v, dict) and "filename" in v and ("content_base64" in v or "text" in v)


def _multipart(body: dict[str, Any]) -> dict[str, tuple]:
    parts: dict[str, tuple] = {}
    for k, v in body.items():
        if v is None:
            continue
        if is_file_value(v):
            parts[k] = file_part(v)
        elif isinstance(v, bool):
            parts[k] = (None, "true" if v else "false")
        elif isinstance(v, (dict, list)):
            parts[k] = (None, json.dumps(v, ensure_ascii=False))
        else:
            parts[k] = (None, str(v))
    return parts


def _file_answer(resp: httpx.Response, ctype: str) -> dict[str, Any]:
    disp = resp.headers.get("content-disposition", "")
    m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)', disp)
    out: dict[str, Any] = {"content_type": ctype, "size_bytes": len(resp.content)}
    if m:
        out["filename"] = m.group(1)
    if len(resp.content) > MAX_DOWNLOAD_BYTES:
        out["note"] = f"File not returned: it is larger than {MAX_DOWNLOAD_BYTES} bytes."
    elif ctype.startswith(_TEXT_TYPES):
        out["text"] = resp.text
    else:
        out["content_base64"] = base64.b64encode(resp.content).decode()
    return {"_file": out}


class GeneratedClient:
    def __init__(self, credentials: tuple[str, str], settings: Settings):
        self._credentials = credentials
        self._settings = settings

    async def request(
        self, method: str, path: str, *, params=None, json_body=None, headers=None, scopes=None,
        form_body=None, multipart_body=None, content=None, content_type=None, **_unused: Any
    ) -> Any:
        if not path.startswith("/"):
            raise VantaApiError(400, "Invalid path")
        is_read = method == "GET"
        client_id, client_secret = self._credentials
        try:
            token = await fetch_access_token(
                client_id, client_secret, self._settings, scope=" ".join(scopes) if scopes else None
            )
        except ToolError as exc:
            raise VantaApiError(None, exc.message, code=exc.code, nothing_sent=True) from exc
        url = self._settings.vanta_base_url.rstrip("/") + path
        hdrs = {"Authorization": f"Bearer {token}", "Accept": "*/*" if is_read else "application/json", **(headers or {})}
        query = {k: v for k, v in (params or {}).items() if v is not None}
        body_kwargs: dict[str, Any] = {}
        if json_body is not None:
            body_kwargs["json"] = json_body
        elif form_body is not None:
            body_kwargs["data"] = form_body
        elif multipart_body is not None:
            try:
                body_kwargs["files"] = _multipart(multipart_body)
            except ValueError as exc:  # also binascii.Error; nothing has been sent
                raise VantaApiError(400, f"Invalid file: {exc}", code="invalid_argument", nothing_sent=True) from exc
        elif content is not None:
            body_kwargs["content"] = content
            hdrs["Content-Type"] = content_type or "text/plain"
        http = _get_http_client()
        for attempt in range(_MAX_RETRIES + 1):
            try:
                resp = await http.request(method, url, params=query, headers=hdrs, **body_kwargs)
            except httpx.RequestError as exc:
                if is_read and attempt < _MAX_RETRIES:
                    await asyncio.sleep(min(2**attempt, _MAX_BACKOFF_SECONDS))
                    continue
                raise VantaApiError(None, f"Network error calling Vanta: {type(exc).__name__}") from exc
            if is_read and (resp.status_code == 429 or resp.status_code >= 500) and attempt < _MAX_RETRIES:
                await asyncio.sleep(_retry_delay(resp, attempt))
                continue
            status = resp.status_code
            if 300 <= status < 400:
                raise VantaApiError(status, f"Vanta answered with a redirect (HTTP {status}); it was not followed")
            if status >= 400:
                why = _reason(resp)
                raise VantaApiError(status, f"Vanta returned HTTP {status}" + (f": {why}" if why else ""))
            ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            if is_read and path.endswith("/media"):  # a file, whatever its type; the answer is the whole file
                return _file_answer(resp, ctype or "application/octet-stream")
            if not resp.content or not resp.content.strip():
                return None if status == 204 or is_read else {"_empty": status}
            if is_read and ctype and "json" not in ctype:
                return _file_answer(resp, ctype)
            try:
                return resp.json()
            except ValueError:
                if not is_read and ctype == "text/csv":
                    return {"result_csv": resp.text[:20000]}
                if is_read:
                    return {"raw_response": resp.text[:2000]}
                raise VantaApiError(status, f"Vanta answered HTTP {status} with a body that is not JSON") from None
        raise VantaApiError(None, "Vanta request failed with no response")
