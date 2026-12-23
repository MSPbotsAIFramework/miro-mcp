"""Review decisions applied on top of the generated operation table (see generated_ops.py).

Every class is registered (read, restricted_read, write, high_risk), each one switched off by default. A GET that returns
member or user data, audit and legal records, export jobs, usage statistics or code is restricted_read. Withheld keys are
removed from every response at every depth. Lists are capped at 50 rows and say how to fetch the next page.
"""
import html
import json
import re

MAX_PAGE = 50

# reads that are not plain: people, audit, legal hold, export, usage, code
DEMOTE_RE = re.compile(r"code_widget|metrics|ai_interaction")

# upstream parameters that are never offered on a registered read (none select or reveal withheld data at the moment)
# (`emails` would let a caller test whether an address is a member, and the address itself is withheld)
DROP_PARAMS: frozenset = frozenset(("emails",))
# tools whose answer is a secret in plain text (a download link is a bearer credential); high_risk, off by default
SECRET_TOOLS = frozenset(("miro_enterprise_create_board_export_task_export_link",))
PAGED_CLASSES = ("read", "restricted_read")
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
    r"(?<!ac)counts?$", r"^total(results)?$", r"purchased$", r"^numberupdated", r"sizeinbytes",
    # photos and self links
    r"photo", r"^location$", r"employeenumber",
)
DROP_PATTERN = "(" + "|".join(_WITHHELD) + ")"
UNTESTED = True

EFFECTS = {}
_SENSITIVE = (
    (re.compile(r"token_info"), "Returns metadata of the access token in use (type, scopes, team, user, creation time); never the token."),
    (re.compile(r"audit_logs|content_item_logs|ai_interaction_logs"),
     "Returns activity records (who did what, when). Email addresses, user names, links and request details are withheld."),
    (re.compile(r"case|legal_hold"), "Returns eDiscovery case and legal hold records. Links and contact details are withheld."),
    (re.compile(r"export_job"), "Returns board export job records (status, boards, creator id). Download links are withheld."),
    (re.compile(r"metrics"), "Returns app usage statistics. Count and total fields are withheld."),
    (re.compile(r"code_widget"), "Returns code snippets stored on the board; script and command fields are withheld."),
    (re.compile(r"members?$|members_|member_|organization|scim_(list|get)_(users|user|groups|group)$"),
     "Returns people records (names, roles, ids). Email addresses, user names, phone numbers and links are withheld."),
)
_HIGH = {
    "miro_enterprise_post_user_sessions_reset": "Signs the user out of every session; they must sign in again. Cannot be undone.",
    "miro_revoke_token_v2": "Revokes the access token used for this call; later calls with it fail until a new token is issued. Cannot be undone.",
    "miro_enterprise_invite_team_member": "Sends an invitation to the user and adds them to the team; removing them again is a separate call.",
    "miro_share_board": "Sends invitations to the listed people and gives them access to the board; access can be removed again.",
    "miro_enterprise_create_board_export_task_export_link": "Creates a new download link for the exported board file; the link is returned and works for anyone who has it until it expires.",
    "miro_enterprise_create_board_export": "Starts an export job of the boards' content; the job can be cancelled with the update-job tool.",
    "miro_scim_create_user": "Provisions a user in the organization (sends no password); the user can be deleted again.",
    "miro_scim_replace_user": "Overwrites every attribute of the user with the body; omitted attributes are cleared. Previous values are not kept.",
    "miro_scim_patch_user": "Changes only the attributes named in the body; previous values are not kept.",
    "miro_scim_delete_user": "Removes the user from the organization; the API cannot restore them (they can be provisioned again).",
    "miro_scim_patch_group": "Changes the team's name or membership as named in the body; previous values are not kept.",
}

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


ADDITIVE = frozenset(("miro_copy_board",))
NOT_IDEMPOTENT = frozenset(("miro_update_group", "miro_copy_board"))
_EFFECT_OVERRIDE = {
    "miro_copy_board": "Creates a new board as a copy of an existing one on every call; the original is unchanged.",
    "miro_update_group": "Replaces the group's contents and assigns it a new group id; previous contents are not kept.",
    "miro_enterprise_post_user_sessions_reset": "Resets the user's sessions.",
    "miro_enterprise_dataclassification_board_set": "Sets the data classification label of the board; the previous label is overwritten.",
}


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
        if path == "/v2/orgs/{org_id}/groups/{group_id}":
            return "Deletes the user group itself; the API cannot restore it."
        if "/members/" in path or path.endswith("/groups/{group_id}"):
            return "Removes the link only; the user, group or team itself stays. It can be added again."
        if "/cases/" in path:
            return "Closes the case or legal hold; closing cannot be reopened through the API."
        return "Deletes it permanently; the API cannot restore it."
    if op["name"] in _EFFECT_OVERRIDE:
        return _EFFECT_OVERRIDE[op["name"]]
    if op["cls"] in ("write", "high_risk"):
        return _CHANGE.get(op["method"], "")
    return ""


def apply(ops):
    for op in ops:
        if op["name"] in ADDITIVE and op["cls"] == "high_risk":
            op["cls"] = "write"  # creates a copy; nothing existing is changed
        if op["cls"] == "read" and DEMOTE_RE.search(op["name"]):
            op["cls"] = "restricted_read"
        op["summary"] = clean(op["summary"])
        if op["cls"] == "restricted_read":
            for pat, text in _SENSITIVE:
                if pat.search(op["name"]):
                    EFFECTS[op["name"]] = text
                    break
        if op["name"] in _HIGH:
            EFFECTS[op["name"]] = _HIGH[op["name"]]
        effect = _effect(op)
        if effect and effect not in op["summary"]:
            op["summary"] = f"{op['summary']} {effect}".strip()
        if op["body"]:
            op["body"] = dict(op["body"], desc=op["body"]["desc"] or "JSON request body")
        params = []
        for p in op["params"]:
            p = dict(p, desc=clean(p["desc"]) or p["wire"].replace("_", " "))
            if p["wire"] in DROP_PARAMS:
                continue
            if op["cls"] in PAGED_CLASSES:
                if p["wire"] == "limit":
                    p.update(type="integer", desc=f"Number of rows to return, 1-{MAX_PAGE} (default {MAX_PAGE}); larger values are refused")
                if p["wire"] == "offset":
                    p.update(type="integer", desc="Number of rows to skip; use the offset named in a truncated reply to get the next page")
                if p["wire"] == "count":
                    p.update(type="integer", desc=f"Number of rows to return, 1-{MAX_PAGE} (default {MAX_PAGE}); larger values are refused")
                if p["wire"] == "startIndex":
                    p.update(type="integer", desc="1-based index of the first row; use the start_index named in a truncated reply to get the next page")
                if p["wire"] == "cursor":
                    p["desc"] = "Cursor from the previous reply; use the cursor named in a truncated reply to get the next page"
            params.append(p)
        if op["cls"] in PAGED_CLASSES and op["method"] == "GET":
            have = {p["py"] for p in params}
            if "limit" not in have and op["name"] in LOCAL_PAGED:
                params.append(_local("limit", f"Rows to return from a list, 1-{MAX_PAGE} (default {MAX_PAGE}); filtered locally"))
                params.append(_local("offset", "Rows of a list to skip; use the offset named in a truncated reply to get the next page"))
        op["params"] = params


def _paged(op):
    """(limit is an upstream parameter, offset is an upstream parameter, cursor is an upstream parameter)"""
    have = {p["py"]: p for p in op["params"]}
    return ((("limit" in have and not have["limit"].get("local")) or "count" in have),
            ("offset" in have and not have["offset"].get("local")),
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

    if op["cls"] in PAGED_CLASSES:
        for name, low in (("limit", 1), ("offset", 0), ("count", 1), ("start_index", 1)):
            if kw.get(name) is None:
                continue
            try:
                v = _int(kw[name])
            except (TypeError, ValueError):
                return error_envelope("invalid_argument", f"{name} must be a whole number")
            if v < low or (name in ("limit", "count") and v > MAX_PAGE):
                what = f"between 1 and {MAX_PAGE}" if name in ("limit", "count") else f"at least {low}"
                return error_envelope("invalid_argument", f"{name} must be {what}; values above {MAX_PAGE} are not accepted")
    upstream_limit = any(p["py"] == "limit" and not p.get("local") for p in op["params"])
    if hasattr(client, "default_limit"):
        client.default_limit = MAX_PAGE if op["cls"] in PAGED_CLASSES and upstream_limit and kw.get("limit") is None else None
    if hasattr(client, "default_count"):
        client.default_count = MAX_PAGE if any(p["py"] == "count" for p in op["params"]) and kw.get("count") is None else None
    return None


def _main_list(data):
    if isinstance(data, list):
        return None, data
    if isinstance(data, dict) and isinstance(data.get("Resources"), list):
        return "Resources", data["Resources"]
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

    if op["cls"] not in PAGED_CLASSES or op["method"] != "GET":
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
    elif key == "Resources" and isinstance(data, dict) and isinstance(data.get("totalResults"), int):
        nxt = _int(kw.get("start_index") or data.get("startIndex") or 1) + len(rows)
        if nxt <= data["totalResults"]:
            out["next"] = f"More rows remain: call again with start_index={nxt}."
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
