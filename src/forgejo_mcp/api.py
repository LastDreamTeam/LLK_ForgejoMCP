"""Forgejo HTTP transport for a single selected account per call."""

from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

import httpx

from .accounts import Accounts, authorization_header


class ForgejoError(Exception):
    """OpenAI: An upstream failure safe to pass to the MCP client."""


_HTTP_ERRORS = {
    400: "invalid_request: Forgejo rejected the request.",
    401: "authentication_rejected: Forgejo rejected the current credential. Check local account status or sign in again.",
    403: "permission_denied: Forgejo denied access to the selected account or token scope.",
    404: "not_found: Forgejo reports the resource as missing. A private resource may also be hidden from this account.",
    409: "conflict: Forgejo reports a conflict with the current resource state.",
    422: "validation_rejected: Forgejo rejected a field or resource state. Check the supplied values in Forgejo.",
    429: "rate_limited: Forgejo or its gateway rejected the request due to a rate limit.",
}


def path_segment(value: str) -> str:
    """OpenAI: Encode one Forgejo path component without changing the fixed API route."""
    # OpenAI: Reject dot segments and characters that reverse proxies may decode
    # before routing. User values can never replace the instance or API prefix.
    if (
        not value
        or value in {".", ".."}
        or any(char in value for char in "/\\%?#")
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ForgejoError(
            "invalid_path: Use plain Forgejo names or relative file path components."
        )
    return quote(value, safe="")


def repository_path(owner: str, repo: str) -> str:
    """OpenAI: Return the fixed repository API path for an owner and repository name."""
    return f"/repos/{path_segment(owner)}/{path_segment(repo)}"


def _redact(value: Any, secret: str) -> Any:
    """OpenAI: Remove an echoed access token from a Forgejo JSON value."""
    # OpenAI: Raw error responses are never surfaced. A customized upstream can
    # still echo a request credential in a success value or even a JSON key.
    if isinstance(value, str):
        return value.replace(secret, "[redacted]")
    if isinstance(value, list):
        return [_redact(item, secret) for item in value]
    if isinstance(value, dict):
        return {
            _redact(key, secret): _redact(item, secret) for key, item in value.items()
        }
    return value


def _check_status(status: int) -> None:
    """OpenAI: Preserve upstream status without returning response headers or body."""
    if 200 <= status < 300:
        return
    if 300 <= status < 400:
        message = "unexpected_redirect: Forgejo redirected the API request. Check the configured instance URL."
    elif status >= 500:
        message = "upstream_error: Forgejo or its gateway returned an error."
    else:
        message = _HTTP_ERRORS.get(
            status, "request_rejected: Forgejo rejected the request."
        )
    raise ForgejoError(f"Forgejo API HTTP {status} {message}")


def _pagination(
    response: httpx.Response, page: int, limit: int
) -> dict[str, int | bool | None]:
    """OpenAI: Report the requested page and any pagination metadata supplied by Forgejo."""
    pagination: dict[str, int | bool | None] = {
        "page": page,
        "limit": limit,
        "has_next": None,
    }
    # OpenAI: The server can clamp page size. Link relations tell us whether
    # a next page exists without guessing from the client-requested limit.
    if "link" in response.headers:
        pagination["has_next"] = "next" in response.links
    try:
        pagination["total"] = int(response.headers["x-total-count"])
    except (KeyError, ValueError):
        pass
    return pagination


class ForgejoAPI:
    """OpenAI: Send typed tool requests with a snapshot of one local account."""

    def __init__(
        self, accounts: Accounts, *, transport: httpx.BaseTransport | None = None
    ):
        """OpenAI: Use the account store and an optional HTTP transport for isolated tests."""
        self.accounts = accounts
        self._transport = transport

    def request(
        self,
        method: str,
        path: str,
        *,
        account: str | None = None,
        params: Mapping[str, str | int] | None = None,
        body: Mapping[str, Any] | None = None,
        page: int | None = None,
        limit: int = 20,
        repository_search: bool = False,
    ) -> dict[str, Any]:
        """OpenAI: Return Forgejo's JSON and the alias used, with optional paging metadata."""
        # OpenAI: Resolve exactly one credential before sending the request.
        # An HTTP error must not retry with an anonymous or different account.
        credentials = self.accounts.credentials(account)
        authorization = authorization_header(credentials.method, credentials.token)
        query = dict(params or {})
        if page is not None:
            query.update(page=page, limit=limit)
        try:
            with httpx.Client(
                timeout=20.0,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                response = client.request(
                    method,
                    f"{credentials.instance.rstrip('/')}/api/v1{path}",
                    headers={
                        "Authorization": authorization,
                        "Accept": "application/json",
                    },
                    params=query,
                    json=body,
                )
        except httpx.TimeoutException:
            suffix = (
                " Check Forgejo for the outcome before retrying this write."
                if method != "GET"
                else ""
            )
            raise ForgejoError(
                f"api_timeout: The connector timed out waiting for Forgejo.{suffix}"
            ) from None
        except httpx.RequestError:
            suffix = (
                " Check Forgejo for the outcome before retrying this write."
                if method != "GET"
                else ""
            )
            raise ForgejoError(
                f"api_unreachable: The connector could not complete an API request to Forgejo. "
                f"Check connectivity, proxy, and TLS.{suffix}"
            ) from None

        _check_status(response.status_code)
        try:
            payload = response.json()
        except ValueError:
            raise ForgejoError(
                "api_response_invalid: Forgejo returned invalid JSON. Check the configured instance URL."
            ) from None

        if repository_search:
            # OpenAI: The search endpoint wraps its repository list in data,
            # unlike the other collection endpoints used here.
            if (
                not isinstance(payload, dict)
                or payload.get("ok") is False
                or not isinstance(payload.get("data"), list)
            ):
                raise ForgejoError(
                    "api_response_invalid: Forgejo returned an invalid repository search result."
                )
            payload = payload["data"]

        if not isinstance(payload, (dict, list)) or (
            page is not None and not isinstance(payload, list)
        ):
            raise ForgejoError(
                "api_response_invalid: Forgejo returned an unexpected response format."
            )

        result = {
            "account": credentials.alias,
            "data": _redact(payload, credentials.token),
        }
        if page is not None:
            result["pagination"] = _pagination(response, page, limit)
        return result
