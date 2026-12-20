"""Typed item metadata reads, limited to items visible through the original tool."""

import re
from mcp.types import ToolAnnotations
from .._json import dump_json_capped, error_envelope
from ..api_client import MiroError
from ._common import NO_CREDS

KINDS = ("app_card", "card", "document", "embed", "image", "shape", "sticky_note", "text", "frame")


def register(mcp, client_factory):
    def add(kind):
        @mcp.tool(
            name=f"miro_get_{kind}",
            description=f"Get visible {kind.replace('_', ' ')} ID, type and timestamps without content or links.",
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True
            ),
            meta={"category": "items", "tags": ["miro", kind], "requiresExplicitGrant": False},
        )
        async def lookup(board_id: str, item_id: str) -> str:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}={0,2}", board_id) or not re.fullmatch(
                r"[A-Za-z0-9_-]{1,128}", item_id
            ):
                return error_envelope("invalid_argument", "Invalid board or item ID", False)
            client = client_factory()
            if client is None:
                return NO_CREDS
            prefix = f"/boards/{board_id}"
            try:
                existing = await client.get(f"{prefix}/items/{item_id}")
                if (
                    not isinstance(existing, dict)
                    or existing.get("id") != item_id
                    or existing.get("type") != kind
                ):
                    return error_envelope("not_found", "No matching visible item", False)
                data = await client.get(f"{prefix}/{kind}s/{item_id}")
                if (
                    not isinstance(data, dict)
                    or data.get("id") != item_id
                    or data.get("type") != kind
                ):
                    return error_envelope("upstream_error", "Mismatched item", False)
                return dump_json_capped(
                    {
                        k: data[k]
                        for k in ("id", "type", "createdAt", "modifiedAt")
                        if isinstance(data.get(k), str) and isinstance(existing.get(k), str)
                    }
                )
            except MiroError as exc:
                return MiroError(exc.status_code, "Item lookup failed").to_envelope()

    for kind in KINDS:
        add(kind)
