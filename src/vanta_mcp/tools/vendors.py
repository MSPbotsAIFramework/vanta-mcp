"""Vanta third-party vendor risk records (tools/vendors.py)."""

import json
from collections.abc import Callable

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .. import client
from ..config import Settings
from ..errors import ToolError

FIELDS = [
    "id",
    "name",
    "status",
    "inherentRiskLevel",
    "residualRiskLevel",
    "websiteUrl",
    "lastSecurityReviewCompletionDate",
    "nextSecurityReviewDueDate",
    "latestDecision",
    "category",
]


def register(
    mcp: FastMCP,
    client_factory: Callable[[], tuple[str, str] | None],
    settings: Settings,
) -> None:
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True))
    async def vanta_get_vendors(
        id: str | None = None,
        name: str | None = None,
        status: str | None = None,
        limit: int = client.DEFAULT_LIMIT,
        cursor: str | None = None,
    ) -> str:
        """List or get third-party vendor risk records.

        Without id: lists vendors, optionally filtered by name or status.
        With id: returns that single vendor's risk levels and review dates,
        or a not_found error."""
        try:
            vanta = await client.build_client(client_factory(), settings)
            if id:
                raw = await vanta.get("vendors", resource_id=id)
                envelope = client.normalize_get_envelope(raw)
                result = {"data": client.project_fields(envelope["data"], FIELDS)}
            else:
                params = {
                    "name": name,
                    "statusMatchesAny": status,
                    "pageSize": client.clamp_limit(limit),
                    "pageCursor": cursor,
                }
                raw = await vanta.get("vendors", params=params)
                envelope = client.normalize_list_envelope(raw)
                result = {
                    "data": [client.project_fields(r, FIELDS) for r in envelope["data"]],
                    "has_more": envelope["has_more"],
                    "next_cursor": envelope["next_cursor"],
                }
            return json.dumps(result, separators=(",", ":"), ensure_ascii=False)
        except ToolError as exc:
            return exc.to_json()

    @mcp.tool(
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
        meta={"category": "vendors", "tags": ["vanta", "reports"], "requiresExplicitGrant": False},
    )
    async def vanta_vendor_page_summary(
        limit: int = client.DEFAULT_LIMIT, cursor: str | None = None
    ) -> str:
        """Count active and other vendors on one page without names or risk records."""
        try:
            vanta = await client.build_client(client_factory(), settings)
            size = client.clamp_limit(limit)
            raw = await vanta.get("vendors", params={"pageSize": size, "pageCursor": cursor})
            result = client.normalize_list_envelope(raw)
            rows = result["data"]
            if (
                not isinstance(rows, list)
                or len(rows) > size
                or any(not isinstance(row, dict) for row in rows)
            ):
                raise ValueError
            active = sum(1 for r in rows if r.get("status") == "ACTIVE")
            next_cursor = result["next_cursor"] if result["has_more"] else None
            if result["has_more"] and (
                not isinstance(next_cursor, str) or not 1 <= len(next_cursor) <= 2048
            ):
                raise ValueError
            return json.dumps(
                {
                    "count": len(rows),
                    "active": active,
                    "other": len(rows) - active,
                    "has_more": result["has_more"],
                    "next_cursor": next_cursor,
                }
            )
        except ToolError as exc:
            return ToolError(exc.code, "Vendor summary unavailable").to_json()
        except (TypeError, KeyError, AttributeError, ValueError):
            return ToolError("upstream_error", "Invalid vendor page").to_json()
