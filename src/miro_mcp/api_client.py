import asyncio
from typing import Any

import httpx

from ._json import error_envelope

_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=10.0, pool=5.0)
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_MAX_RETRIES = 3
_MAX_BACKOFF_SECONDS = 20.0

# One shared connection pool for the process lifetime. No credentials are
# ever stored on it — the access token is passed per-request via headers
# built by each MiroClient instance, so sharing the pool across
# tenants/requests is safe (see server.py's contextvar-based credential
# isolation, which is what actually keeps tenants apart).
_http_client: httpx.AsyncClient | None = None


def _get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None:
        _http_client = httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=True)
    return _http_client


# status_code -> (error code, retryable). status_code 0 means a network/
# connection-level failure (no response at all).
_STATUS_TO_CODE: dict[int, tuple[str, bool]] = {
    0: ("upstream_error", True),
    400: ("invalid_argument", False),
    401: ("unauthorized", False),
    403: ("unauthorized", False),
    404: ("not_found", False),
    422: ("invalid_argument", False),
    429: ("rate_limited", True),
}


def _classify(status_code: int) -> tuple[str, bool]:
    if status_code in _STATUS_TO_CODE:
        return _STATUS_TO_CODE[status_code]
    if status_code >= 500:
        return "upstream_error", True
    return "invalid_argument", False


UNKNOWN_PREFIX = "The change may have been made. Check the record before sending it again."
REFUSED_PREFIX = "Not executed: nothing was changed. Try again in a little while."


class MiroError(Exception):
    def __init__(self, status_code: int, message: str, outcome: str | None = None):
        self.status_code = status_code
        # For a spec-generated write: "unknown" = it may have run, "refused" = it did not run (429). None otherwise.
        self.outcome = outcome
        if outcome == "unknown":
            message = f"{UNKNOWN_PREFIX} {message}"
        elif outcome == "refused":
            message = f"{REFUSED_PREFIX} {message}"
        self.message = message
        super().__init__(f"Miro API error {status_code}: {message}")

    @property
    def refused(self) -> bool | None:
        """Read by tools/generated.py: True when the vendor did not run the write, False when it may have."""
        return None if self.outcome is None else self.outcome == "refused"

    def to_envelope(self) -> str:
        code, retryable = _classify(self.status_code)
        if self.outcome == "unknown":
            retryable = False
        elif self.outcome == "refused":
            retryable = True
        return error_envelope(code, self.message, retryable)


class MiroClient:
    """Async httpx client wrapping the Miro REST API v2.

    Auth: Authorization: Bearer <token>, exactly the value the caller
    supplied in X-Miro-Access-Token — this service never exchanges,
    refreshes, or stores a token.

    Reuses the module-level connection pool (see _get_http_client) across
    every call made through this instance, rather than opening a new
    connection per request.
    """

    def __init__(self, access_token: str, base_url: str = "https://api.miro.com/v2"):
        self._base_url = base_url.rstrip("/")
        self._headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _clean_params(self, params: dict | None) -> dict:
        if not params:
            return {}
        return {k: v for k, v in params.items() if v is not None}

    async def get(self, path: str, params: dict | None = None) -> Any:
        return await self._request("GET", path, params=self._clean_params(params))

    async def frame_get(self, path: str, params: dict | None = None) -> Any:
        """Read metadata on the official origin only, without redirect or retry."""
        if self._base_url != "https://api.miro.com/v2":
            raise ValueError
        try:
            async with httpx.AsyncClient(
                timeout=_TIMEOUT, follow_redirects=False, trust_env=False,
            ) as isolated:
                response = await isolated.get(
                    self._base_url + path, headers=self._headers,
                    params=self._clean_params(params),
                )
        except httpx.RequestError:
            raise ValueError from None
        if response.status_code != 200:
            raise ValueError
        return response.json()

    async def post(self, path: str, body: dict | None = None) -> Any:
        return await self._request("POST", path, json_body=_clean_body(body or {}), strict_json=True)

    async def patch(self, path: str, body: dict | None = None) -> Any:
        return await self._request("PATCH", path, json_body=_clean_body(body or {}), strict_json=True)

    async def delete(self, path: str) -> Any:
        return await self._request("DELETE", path, strict_json=True)

    async def _request(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        json_body: dict | None = None,
        *,
        extra_headers: dict[str, str] | None = None,
        full_url: str | None = None,
        safe_retry: bool = True,
        write: bool = False,
        strict_json: bool = False,
    ) -> Any:
        """write=True (spec-generated writes): one attempt, no redirects, never retried (a 429 is reported as not executed).
        safe_retry=False: retry on 429 only, never on network errors or 5xx."""
        client = _get_http_client()
        url = full_url or f"{self._base_url}{path}"
        headers = {**(extra_headers or {}), **self._headers}

        last_exc: Exception | None = None
        retries = 0 if write else _MAX_RETRIES
        for attempt in range(retries + 1):
            try:
                if write:
                    resp = await client.request(
                        method, url, headers=headers, params=params, json=json_body, follow_redirects=False
                    )
                else:
                    resp = await client.request(
                        method, url, headers=headers, params=params, json=json_body
                    )
            except httpx.RequestError as e:
                last_exc = e
                if write:
                    raise MiroError(0, f"{e or type(e).__name__}", "unknown") from e
                if attempt < _MAX_RETRIES and safe_retry:
                    await asyncio.sleep(min(2**attempt, _MAX_BACKOFF_SECONDS))
                    continue
                raise MiroError(0, f"{e or type(e).__name__} (url={url})") from e

            if (
                not write
                and resp.status_code in (_RETRYABLE_STATUS if safe_retry else {429})
                and attempt < _MAX_RETRIES
            ):
                delay = self._retry_delay(resp, attempt)
                await asyncio.sleep(delay)
                continue

            if write:
                self._write_outcome(method, path, resp)
            self._raise_for_status(resp)
            if strict_json and not write and resp.content.strip():  # a 2xx that is not JSON confirms nothing
                try:
                    resp.json()
                except ValueError:
                    raise MiroError(resp.status_code, f"Miro answered {method} {path} with a response that is not JSON (HTTP {resp.status_code}).", "unknown") from None
            return self._parse_body(resp)

        # Unreachable in practice (loop always returns or raises above), but
        # keeps type checkers happy and guards against future edits.
        if last_exc:
            raise MiroError(0, f"{last_exc}") from last_exc
        raise MiroError(0, "request failed with no response")

    def _retry_delay(self, resp: httpx.Response, attempt: int) -> float:
        retry_after = resp.headers.get("Retry-After")
        if retry_after:
            try:
                return min(float(retry_after), _MAX_BACKOFF_SECONDS)
            except ValueError:
                pass
        return min(2**attempt, _MAX_BACKOFF_SECONDS)

    def _write_outcome(self, method: str, path: str, resp: httpx.Response) -> None:
        """Say so when the result of a write is unclear: 5xx, 408, redirect, an empty answer other than 204, or a 2xx body that is not JSON."""
        st = resp.status_code
        if st == 429:
            raise MiroError(st, self._error_text(resp), "refused")
        if st >= 500 or st in (408, 425):
            raise MiroError(st, self._error_text(resp), "unknown")
        if 300 <= st < 400:
            raise MiroError(st, f"Miro answered {method} {path} with a redirect (HTTP {st}).", "unknown")
        if st < 300 and st != 204 and not resp.content.strip():
            raise MiroError(st, f"Miro answered {method} {path} with an empty response (HTTP {st}).", "unknown")
        if st < 300 and resp.content.strip():
            try:
                resp.json()
            except ValueError:
                raise MiroError(st, f"Miro answered {method} {path} with a response that is not JSON (HTTP {st}).", "unknown") from None

    @staticmethod
    def _error_text(resp: httpx.Response) -> str:
        try:
            detail = resp.json()
            return (detail.get("message") or str(detail)) if isinstance(detail, dict) else str(detail)
        except Exception:
            return resp.text

    def _parse_body(self, resp: httpx.Response) -> Any:
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError:
            return {"raw_response": resp.text}

    def _raise_for_status(self, resp: httpx.Response) -> None:
        if resp.status_code >= 400:
            try:
                detail = resp.json()
                if isinstance(detail, dict):
                    msg = detail.get("message") or str(detail)
                else:
                    msg = str(detail)
            except Exception:
                msg = resp.text
            raise MiroError(resp.status_code, msg)


def _clean_body(data: dict[str, Any]) -> dict[str, Any]:
    """Drop None-valued keys from a JSON request body (Miro rejects some
    fields if present with a null value rather than simply omitted)."""
    return {k: v for k, v in data.items() if v is not None}


SCIM_ROOT = "https://miro.com/api/v1/scim"
SCIM_SEGMENTS = frozenset(("Users", "Groups", "ServiceProviderConfig", "ResourceTypes", "Schemas"))


class GeneratedClient:
    """Adapter for spec-generated tools: returns only the body; spec paths (/v2/..., /v1/...) are
    rooted at the API host. A write is sent once: no retry (a 429 included), no redirect."""

    def __init__(self, client: MiroClient) -> None:
        self._client = client
        self.default_limit: int | None = None  # page size for a read that was given none
        self.default_count: int | None = None  # same, for SCIM lists

    async def request(
        self, method: str, path: str, *, params=None, json_body=None, headers=None, **_unused: Any
    ) -> Any:
        if not path.startswith("/"):
            raise MiroError(400, "Invalid path")
        if self.default_limit and method == "GET" and "limit" not in (params or {}):
            params = {**(params or {}), "limit": self.default_limit}
        if self.default_count and method == "GET" and "count" not in (params or {}):
            params = {**(params or {}), "count": self.default_count}
        base = self._client._base_url
        root = base[: -len("/v2")] if base.endswith("/v2") else base
        if path.split("/")[1] in SCIM_SEGMENTS:  # SCIM lives under its own root, not under the REST API root
            root = SCIM_ROOT if base == "https://api.miro.com/v2" else base + "/scim"
        return await self._client._request(
            method,
            path,
            params=self._client._clean_params(params),
            json_body=json_body,
            extra_headers=headers,
            full_url=root + path,
            safe_retry=method == "GET",
            write=method != "GET",
        )
