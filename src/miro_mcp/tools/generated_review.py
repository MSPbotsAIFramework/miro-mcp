"""Review decisions applied on top of the generated operation table (see generated_ops.py).

Only plain reads are registered. A GET that returns member or user data, audit and legal records, export jobs, usage
statistics or code is restricted_read and stays unregistered. Withheld keys are removed from every response at every depth.
Lists are capped at 50 rows and say how to fetch the next page.
"""
import html
import json
import re

MAX_PAGE = 50

# reads that are not plain: people, audit, legal hold, export, usage, code
DEMOTE_RE = re.compile(r"code_widget|metrics|ai_interaction")

# upstream parameters that are never offered on a registered read (none select or reveal withheld data at the moment)
DROP_PARAMS: frozenset = frozenset()
# list reads with no upstream paging: limit and offset are applied here
LOCAL_PAGED = frozenset(("miro_get_tags_from_item",))

_WITHHELD = (
    # secrets
    r"pass(word|wd|phrase|code)", r"pwd", r"secret", r"token", r"api[_\s-]?key", r"credential", r"certificate", r"signature",
    r"bearer", r"authoriz", r"(private|public|integration|activation|webhook|encryption|licen[cs]e|access|client)[_\s-]?key",
    r"connection[_\s-]?string",
    # money (cost centres, currency and tax rates stay)
    r"cost(?![_\s-]?cent)", r"pric(e|ing)", r"margin", r"revenue", r"budget", r"markup", r"profit",
    r"(hourly|billing|bill|charge)[_\s-]?rates?",
    # custom fields
    r"custom[_\s-]?(field|attribute|propert)", r"^fields$",
    # urls, links, report and published ids
    r"url$", r"^url", r"uri$", r"^uri", r"link$", r"links$", r"^link", r"href", r"published[_\s-]?id", r"report[_\s-]?access",
    # request payloads, scripts, logs, output
    r"request[_\s-]?body", r"automation[_\s-]?params", r"uri[_\s-]?params", r"^command", r"command$", r"^script", r"script$",
    r"^logs?$", r"[_\s-]logs?$", r"^trace", r"trace$", r"stdout", r"stderr",
    # personal contact data
    r"e[_\s-]?mail", r"phone", r"mobile", r"user[_\s-]?name", r"^login", r"login$",
    # counts ('account' ends in 'count' too)
    r"(?<!ac)counts?$",
)
DROP_PATTERN = "(" + "|".join(_WITHHELD) + ")"
UNTESTED = True

_TAGS = re.compile(r"<[^>]*>")
_SCOPE = re.compile(r"\s*(<br\s*/?>)*\s*<h\d>\s*(Required scope|Rate limiting).*", re.IGNORECASE | re.DOTALL)

_CHANGE = {
    "POST": "Creates a new record.",
    "PUT": "Replaces or changes the existing record.",
    "PATCH": "Changes the existing record.",
    "DELETE": "Deletes data and the API has no undo for it.",
}


def clean(text):
    """Plain description: no HTML, no scope or rate-limit boilerplate, no cut-off last sentence."""
    if not text:
        return text
    cut = text.rstrip().endswith("…")
    text = _SCOPE.sub("", text)
    for _ in range(2):
        text = html.unescape(text)
    text = _TAGS.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([.,;:])", r"\1", text)
    if cut and "…" in text:
        head = text[:-1]
        end = max(head.rfind(". "), head.rfind("? "))
        text = head[: end + 1] if end > 0 else head.rstrip() + "..."
    return text


def _local(py, desc):
    return {"py": py, "wire": py, "loc": "local", "req": False, "type": "integer", "item": None, "enum": None, "csv": False,
            "desc": desc, "local": True}


def _effect(op):
    """What a write does, for the description."""
    path = op["path"]
    if op["method"] == "DELETE":
        if path == "/v2/boards/{board_id}":
            return ""
        if path.endswith("/tags/{tag_id}"):
            return "Deletes the tag and removes it from every card and sticky note on the board; the API cannot restore it."
        if path.endswith("/groups/{group_id}") and "/boards/{board_id}/groups/" in path and path.startswith("/v2/boards/"):
            return "Ungroups the items; with delete_items=true the grouped items are deleted too and cannot be restored through the API."
        if "/members/" in path or path.endswith("/groups/{group_id}"):
            return "Removes the link only; the user, group or team itself stays. It can be added again."
        if "/cases/" in path:
            return "Closes the case or legal hold; closing cannot be reopened through the API."
        return "Deletes it permanently; the API cannot restore it."
    if op["cls"] in ("write", "high_risk"):
        return _CHANGE.get(op["method"], "")
    return ""


def apply(ops):
    for op in ops:
        if op["cls"] == "read" and DEMOTE_RE.search(op["name"]):
            op["cls"] = "restricted_read"
        op["summary"] = clean(op["summary"])
        effect = _effect(op)
        if effect and effect not in op["summary"]:
            op["summary"] = f"{op['summary']} {effect}".strip()
        if op["body"]:
            op["body"] = dict(op["body"], desc=op["body"]["desc"] or "JSON request body")
        params = []
        for p in op["params"]:
            p = dict(p, desc=clean(p["desc"]) or p["wire"].replace("_", " "))
            if op["cls"] == "read":
                if p["wire"] in DROP_PARAMS:
                    continue
                if p["wire"] == "limit":
                    p.update(type="integer", desc=f"Number of rows to return, 1-{MAX_PAGE} (default {MAX_PAGE}); larger values are refused")
                if p["wire"] == "offset":
                    p.update(type="integer", desc="Number of rows to skip; use the offset named in a truncated reply to get the next page")
                if p["wire"] == "cursor":
                    p["desc"] = "Cursor from the previous reply; use the cursor named in a truncated reply to get the next page"
            params.append(p)
        if op["cls"] == "read" and op["method"] == "GET":
            have = {p["py"] for p in params}
            if "limit" not in have and op["name"] in LOCAL_PAGED:
                params.append(_local("limit", f"Rows to return from a list, 1-{MAX_PAGE} (default {MAX_PAGE}); filtered locally"))
                params.append(_local("offset", "Rows of a list to skip; use the offset named in a truncated reply to get the next page"))
        op["params"] = params


def _paged(op):
    """(limit is an upstream parameter, offset is an upstream parameter, cursor is an upstream parameter)"""
    have = {p["py"]: p for p in op["params"]}
    return (("limit" in have and not have["limit"].get("local")), ("offset" in have and not have["offset"].get("local")),
            "cursor" in have)


def _int(v):
    if isinstance(v, bool):
        raise ValueError
    f = float(v)
    if f != int(f):
        raise ValueError
    return int(f)


async def guard(op, kw, client):
    """Refuse a bad page size before any request; ask the upstream for at most MAX_PAGE rows when none was given."""
    from .generated import error_envelope

    if op["cls"] == "read":
        for name, low in (("limit", 1), ("offset", 0)):
            if kw.get(name) is None:
                continue
            try:
                v = _int(kw[name])
            except (TypeError, ValueError):
                return error_envelope("invalid_argument", f"{name} must be a whole number")
            if v < low or (name == "limit" and v > MAX_PAGE):
                what = f"between 1 and {MAX_PAGE}" if name == "limit" else f"at least {low}"
                return error_envelope("invalid_argument", f"{name} must be {what}; values above {MAX_PAGE} are not accepted")
    upstream_limit = _paged(op)[0]
    if hasattr(client, "default_limit"):
        client.default_limit = MAX_PAGE if op["cls"] == "read" and upstream_limit and kw.get("limit") is None else None
    return None


def _main_list(data):
    if isinstance(data, list):
        return None, data
    if isinstance(data, dict):
        lists = [(k, v) for k, v in data.items() if isinstance(v, list)]
        if len(lists) == 1:
            return lists[0]
    return False, None


def _nested_cut(o):
    if isinstance(o, dict):
        return "_truncated" in o or any(_nested_cut(v) for v in o.values())
    return isinstance(o, list) and any(_nested_cut(v) for v in o)


def shape(op, kw, data):
    """Slice and fit a list reply, and say how to get the rest; None leaves the reply to the default renderer."""
    from . import generated as g

    if op["cls"] != "read":
        return None
    key, rows = _main_list(data)
    if key and g.DROP_PATTERN.search(str(key).lower()):
        return None  # the list itself is withheld: let the default renderer drop it
    upstream_limit, upstream_offset, upstream_cursor = _paged(op)
    if rows is None:
        return _hint_cut(g.render(data), kw)
    local = not upstream_limit
    skip = max(_int(kw.get("offset") or 0), 0) if local else 0
    size = min(max(_int(kw.get("limit") or MAX_PAGE), 1), MAX_PAGE)
    window = rows[skip:skip + size] if local else rows[:MAX_PAGE]
    others = g.slim({k: v for k, v in data.items() if k != key and not isinstance(v, list)}) if key else {}
    n = len(window)
    while True:
        part = g.slim(window[:n])
        out = {**others, key: part} if key else {"items": part}
        text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        if len(text) <= g.MAX_CHARS or n <= 1:
            break
        n = max(n // 2, 1)
    cut = n < len(window)
    more_local = local and skip + n < len(rows)
    next_cursor = data.get("cursor") if isinstance(data, dict) else None
    if local and (cut or more_local):
        out["next"] = f"More rows remain: call again with offset={skip + n}."
    elif cut and upstream_offset:
        out["next"] = (f"Only {n} of {len(rows)} rows fit in this reply: call again with offset="
                       f"{_int(kw.get('offset') or data.get('offset') or 0) + n}.")
    elif cut:
        out["next"] = f"Only {n} of {len(rows)} rows fit in this reply; ask for a smaller limit, or narrow the request."
    elif upstream_cursor and isinstance(next_cursor, str) and next_cursor:
        out["next"] = f"More rows may remain: call again with cursor={next_cursor}."
    elif upstream_offset and isinstance(data, dict) and isinstance(data.get("total"), int):
        nxt = _int(kw.get("offset") or data.get("offset") or 0) + len(rows)
        if nxt < data["total"]:
            out["next"] = f"More rows remain: call again with offset={nxt}."
    if _nested_cut(out):
        out.setdefault("next", "Some long lists inside the rows were cut; fetch a single record for the rest.")
    if cut or more_local:
        out["truncated"] = True
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def _hint_cut(text, kw):
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    if isinstance(parsed, dict) and parsed.get("truncated") is True:
        parsed["next"] = "The reply was cut at the size limit; narrow the request."
        return json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
    return None


re.compile(DROP_PATTERN)  # fail at import if the pattern is broken
