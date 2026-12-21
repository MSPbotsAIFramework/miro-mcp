"""Frame membership is disclosed only when generic item reads already show it."""
import re
from mcp.types import ToolAnnotations

from .._json import error_envelope
from ..api_client import MiroError
from ._common import NO_CREDS, list_envelope
from .typed_items import KINDS

BOARD = re.compile(r"[A-Za-z0-9_-]{1,128}={0,2}")
ID = re.compile(r"[1-9][0-9]{0,18}")
CURSOR = re.compile(r"[A-Za-z0-9_+/.-]{1,512}={0,2}")


def check(obj, board):
    if type(obj) is not dict or obj.get("error") or obj.get("errors"):
        raise ValueError
    for key in ("boardId", "board_id"):
        if obj.get(key, board) != board:
            raise ValueError
    if "board" in obj and (not isinstance(obj["board"], dict) or obj["board"].get("id") != board):
        raise ValueError


def parent_matches(obj, board, frame):
    for key in ("parent_item_id", "parentItemId", "parentId", "parent_id"):
        if obj.get(key, frame) != frame:
            raise ValueError
    if "parent" in obj:
        check(obj["parent"], board)
        if obj["parent"]["id"] != frame:
            raise ValueError


def register(mcp, client_factory):
    @mcp.tool(
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
        meta={"category": "items", "tags": ["miro", "frame"], "requiresExplicitGrant": False},
    )
    async def miro_list_frame_item_types(board_id: str, frame_id: str, cursor: str | None = None) -> str:
        """List up to ten verified child IDs and types of a visible frame. No content or authors."""
        if not BOARD.fullmatch(board_id) or not ID.fullmatch(frame_id) or (
            cursor is not None and not CURSOR.fullmatch(cursor)
        ):
            return error_envelope("invalid_argument", "Invalid board, frame or cursor", False)
        client = client_factory()
        if client is None:
            return NO_CREDS
        path = f"/boards/{board_id}/items"
        try:
            frame = await client.frame_get(f"{path}/{frame_id}")
            check(frame, board_id)
            if frame.get("id") != frame_id or frame.get("type") != "frame":
                raise ValueError
            page = await client.frame_get(path, {"parent_item_id": frame_id, "limit": 10, "cursor": cursor})
            check(page, board_id)
            parent_matches(page, board_id, frame_id)
            rows = page["data"]
            token = page.get("cursor")
            if token is not None and (not CURSOR.fullmatch(token) or token == cursor):
                raise ValueError
            if type(rows) is not list or len(rows) > 10:
                raise ValueError
            seen = {frame_id}
            items = []
            for row in rows:
                check(row, board_id)
                item_id, kind = row["id"], row["type"]
                if not ID.fullmatch(item_id) or item_id in seen or kind not in KINDS:
                    raise ValueError
                seen.add(item_id)
                parent = row["parent"]
                parent_matches(row, board_id, frame_id)
                if parent["id"] != frame_id:
                    raise ValueError
                original = await client.frame_get(f"{path}/{item_id}")
                check(original, board_id)
                parent_matches(original, board_id, frame_id)
                if (original["id"], original["type"], original["parent"]["id"]) != (item_id, kind, frame_id):
                    raise ValueError
                items.append({"id": item_id, "type": kind})
            return list_envelope("items", items, token)
        except (MiroError, ValueError, KeyError, TypeError):
            return error_envelope("upstream_error", "Unable to verify frame items", False)
