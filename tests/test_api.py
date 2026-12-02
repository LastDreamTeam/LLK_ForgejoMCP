"""Regressions for credential routing and Forgejo response handling."""

import json
from dataclasses import dataclass, field

import httpx
import pytest

from forgejo_mcp.api import ForgejoAPI, ForgejoError, repository_path

PAT = "test-token-a8713f09"
OAUTH = "test-oauth-51bba053"


@dataclass(frozen=True)
class Credentials:
    """OpenAI: The account snapshot fields consumed by the API."""

    alias: str
    instance: str
    method: str
    token: str = field(repr=False)


class AccountStore:
    """OpenAI: Track every account lookup without relying on a local credential store."""

    def __init__(self):
        """OpenAI: Register two seeded accounts on different Forgejo instances."""
        self.active = "office"
        self.lookups = []
        self.profiles = {
            "office": Credentials(
                "office", "https://forge.example:8443/forge", "pat", PAT
            ),
            "personal": Credentials("personal", "https://git.example", "oauth", OAUTH),
        }

    def credentials(self, alias=None):
        """OpenAI: Record the requested alias and return the corresponding snapshot."""
        self.lookups.append(alias)
        return self.profiles[self.active if alias is None else alias]


def test_pin_account_use_native_header_and_report_paging():
    """OpenAI: A mid-request account switch affects future requests only."""
    accounts = AccountStore()
    requests = []

    def upstream(request):
        """OpenAI: Simulate a switch while a request is already in flight."""
        requests.append(request)
        accounts.active = "personal"
        return httpx.Response(
            200,
            headers={
                "link": '<https://forge.example/unused>; rel="next"',
                "x-total-count": "121",
            },
            json={"ok": True, "data": [{"full_name": "test/project"}]},
        )

    api = ForgejoAPI(accounts, transport=httpx.MockTransport(upstream))
    result = api.request(
        "GET", "/repos/search", page=2, limit=20, repository_search=True
    )
    assert result == {
        "account": "office",
        "data": [{"full_name": "test/project"}],
        "pagination": {"page": 2, "limit": 20, "has_next": True, "total": 121},
    }
    assert (
        requests[0].url
        == "https://forge.example:8443/forge/api/v1/repos/search?page=2&limit=20"
    )
    assert requests[0].headers["authorization"] == f"token {PAT}"
    assert accounts.lookups == [None]

    explicit = api.request(
        "GET", "/repos/search", account="personal", repository_search=True
    )
    assert explicit["account"] == "personal"
    assert requests[1].url == "https://git.example/api/v1/repos/search"
    assert requests[1].headers["authorization"] == f"Bearer {OAUTH}"
    assert accounts.lookups == [None, "personal"]


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (302, "unexpected_redirect"),
        (401, "authentication_rejected"),
        (403, "permission_denied"),
        (404, "not_found"),
        (422, "validation_rejected"),
        (503, "upstream_error"),
    ],
)
def test_forward_forgejo_status_without_redirect_retry_or_body(status, reason):
    """OpenAI: Every upstream rejection terminates with its own safe diagnosis."""
    accounts = AccountStore()
    requests = []

    def upstream(request):
        """OpenAI: Return a hostile upstream error containing the credential."""
        requests.append(request)
        return httpx.Response(
            status,
            headers={"location": f"https://other.example/{PAT}"},
            json={"message": PAT},
        )

    api = ForgejoAPI(accounts, transport=httpx.MockTransport(upstream))
    with pytest.raises(ForgejoError, match=rf"HTTP {status} {reason}") as error:
        api.request("GET", "/repos/test/private")
    assert len(requests) == 1
    assert accounts.lookups == [None]
    assert PAT not in str(error.value)


def test_write_timeout_requires_check_before_retry():
    """OpenAI: An uncertain write must not automatically retry."""
    calls = []

    def upstream(request):
        """OpenAI: Time out after inspecting the transmitted write."""
        calls.append(request.method)
        assert json.loads(request.content) == {"title": "example"}
        raise httpx.ReadTimeout(f"unsafe error text {PAT}")

    api = ForgejoAPI(AccountStore(), transport=httpx.MockTransport(upstream))
    with pytest.raises(ForgejoError, match="Check Forgejo for the outcome") as error:
        api.request("POST", "/repos/test/project/issues", body={"title": "example"})
    assert calls == ["POST"]
    assert PAT not in str(error.value)


def test_no_token_from_success_even_when_echoed_as_key_or_value():
    """OpenAI: A nonstandard successful response must not leak its request credential."""

    def upstream(request):
        """OpenAI: Return a response containing the credential in nested fields."""
        return httpx.Response(200, json={"body": [PAT], PAT: "echo"})

    api = ForgejoAPI(AccountStore(), transport=httpx.MockTransport(upstream))
    assert api.request("GET", "/repos/test/project") == {
        "account": "office",
        "data": {"body": ["[redacted]"], "[redacted]": "echo"},
    }


@pytest.mark.parametrize(
    "name", ["", "..", "foo/bar", "foo\\bar", "%2f", "foo?token=value", "foo#bar"]
)
def test_repo_path_cannot_rewrite_api_route(name):
    """OpenAI: Reject path overrides and reverse-proxy ambiguity before using credentials."""
    with pytest.raises(ForgejoError, match="invalid_path"):
        repository_path("test", name)
