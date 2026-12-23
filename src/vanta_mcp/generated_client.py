"""Adapter for the spec-generated tools (tools/generated.py): one generic request against api.vanta.com.

The OAuth2 client_credentials token is exchanged per call (never cached, same as the hand-written
tools) with the scope the operation needs. Only GET is retried on network errors / 5xx; a 429 is
refused before processing and may be retried for any method; any other write is sent exactly once.
"""

import asyncio
from typing import Any

import httpx

from .auth import fetch_access_token
from .client import _MAX_BACKOFF_SECONDS, _MAX_RETRIES, _get_http_client, _retry_delay
from .config import Settings


class VantaApiError(Exception):
    def __init__(self, status_code: int | None, message: str):
        self.status_code = status_code
        super().__init__(message)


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
        client_id, client_secret = self._credentials
        token = await fetch_access_token(
            client_id, client_secret, self._settings, scope=" ".join(scopes) if scopes else None
        )
        url = self._settings.vanta_base_url.rstrip("/") + path
        hdrs = {"Authorization": f"Bearer {token}", "Accept": "application/json", **(headers or {})}
        query = {k: v for k, v in (params or {}).items() if v is not None}
        body_kwargs: dict[str, Any] = {}
        if json_body is not None:
            body_kwargs["json"] = json_body
        elif form_body is not None:
            body_kwargs["data"] = form_body
        elif multipart_body is not None:
            # text fields as multipart/form-data parts (httpx sets the boundary header)
            body_kwargs["files"] = {k: (None, v if isinstance(v, str) else str(v)) for k, v in multipart_body.items()}
        elif content is not None:
            body_kwargs["content"] = content
            hdrs["Content-Type"] = content_type or "text/plain"
        http = _get_http_client()
        for attempt in range(_MAX_RETRIES + 1):
            try:
                resp = await http.request(method, url, params=query, headers=hdrs, **body_kwargs)
            except httpx.RequestError as exc:
                if method == "GET" and attempt < _MAX_RETRIES:
                    await asyncio.sleep(min(2**attempt, _MAX_BACKOFF_SECONDS))
                    continue
                raise VantaApiError(None, f"Network error calling Vanta: {type(exc).__name__}") from exc
            retry = resp.status_code == 429 or (method == "GET" and resp.status_code >= 500)
            if retry and attempt < _MAX_RETRIES:
                await asyncio.sleep(_retry_delay(resp, attempt))
                continue
            if resp.status_code >= 400:
                raise VantaApiError(resp.status_code, f"Vanta returned HTTP {resp.status_code}")
            if not resp.content or not resp.content.strip():
                return None
            try:
                return resp.json()
            except ValueError:
                return {"raw_response": resp.text[:2000]}
        raise VantaApiError(None, "Vanta request failed with no response")
