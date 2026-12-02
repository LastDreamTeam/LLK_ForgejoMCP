"""Regression checks for account isolation and interactive OAuth boundaries."""

import base64
import hashlib
import json
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, build_opener

import httpx
import pytest

from forgejo_mcp import account_cli, accounts, oauth


class MemoryVault:
    """OpenAI: Keep synthetic grants in memory while exercising the actual profile manifest."""

    def __init__(self):
        """OpenAI: Start without any stored grants."""
        self.entries = {}

    def get_password(self, service, key):
        """OpenAI: Provide the exact synthetic grant selected by the store."""
        return self.entries.get((service, key))

    def set_password(self, service, key, value):
        """OpenAI: Simulate a successful credential-vault write."""
        self.entries[(service, key)] = value

    def delete_password(self, service, key):
        """OpenAI: Delete exactly one synthetic grant from the test vault."""
        del self.entries[(service, key)]


@pytest.fixture
def configured(tmp_path, monkeypatch):
    """OpenAI: Set up distinct synthetic identities and an isolated profile directory."""
    vault = MemoryVault()
    issued = {
        "token first-private-value": httpx.Response(
            200, json={"id": 1, "login": "one"}
        ),
        "token second-private-value": httpx.Response(
            200, json={"id": 2, "login": "two"}
        ),
        "token renamed-private-value": httpx.Response(
            200, json={"id": 1, "login": "one-renamed"}
        ),
        "token restricted-private-value": httpx.Response(
            403,
            json={
                "message": "token does not have at least one of required scope(s): [read:user]"
            },
        ),
        "token rejected-private-value": httpx.Response(
            401, json={"message": "rejected-private-value"}
        ),
        "token echoed-private-value": httpx.Response(
            200, json={"id": 4, "login": "echoed-private-value"}
        ),
        "Bearer oauth-private-value": httpx.Response(
            200, json={"id": 3, "login": "three"}
        ),
    }

    def get(url, *, headers, follow_redirects, **kwargs):
        """OpenAI: Serve only the expected account identity endpoint."""
        assert url.endswith("/api/v1/user")
        assert follow_redirects is False
        return issued[headers["Authorization"]]

    monkeypatch.setattr(accounts.httpx, "get", get)
    return accounts.Accounts(tmp_path, vault), vault


def test_select_rename_remove_keep_account_binding(configured):
    """OpenAI: Switch across instances, keep existing snapshots and remove without fallback."""
    store, vault = configured
    assert store.status() == {"active": None}
    store.connect(
        "https://forge.test:443/base/",
        "work",
        "pat",
        oauth.TokenGrant("first-private-value"),
    )
    store.connect(
        "https://other.test:8443",
        "bot",
        "pat",
        oauth.TokenGrant("second-private-value"),
    )
    assert store.status()["active"]["alias"] == "work"
    first = store.credentials()
    store.select("bot")
    assert store.credentials().token == "second-private-value"
    assert first.token == "first-private-value"
    assert first.instance == "https://forge.test/base"
    assert store.credentials("work").token == first.token
    assert "first-private-value" not in repr(first)

    store.rename("bot", "自动化")
    assert store.status()["active"]["alias"] == "自动化"
    assert store.credentials().instance == "https://other.test:8443"
    assert len(vault.entries) == 2
    assert "private-value" not in store.path.read_text(encoding="utf-8")
    assert store.remove("自动化")["credential_removed"]
    assert store.status() == {"active": None}
    assert len(vault.entries) == 1
    with pytest.raises(accounts.AccountError, match="尚未选择"):
        store.credentials()


def test_identity_cannot_echo_the_token(configured):
    """OpenAI: Reject a malformed identity without persisting or returning the token."""
    store, vault = configured
    token = "echoed-private-value"
    with pytest.raises(accounts.AccountError, match="未返回有效的登录身份") as error:
        store.connect("https://forge.test", "work", "pat", oauth.TokenGrant(token))
    assert token not in str(error.value)
    assert store.status() == {"active": None}
    assert not vault.entries


def test_limited_pat_and_safe_rotation(configured):
    """OpenAI: Allow confirmed scope denial while preserving a known identity during rotation."""
    store, vault = configured
    store.connect(
        "https://forge.test", "work", "pat", oauth.TokenGrant("first-private-value")
    )
    limited = store.connect(
        "https://forge.test",
        "limited",
        "pat",
        oauth.TokenGrant("restricted-private-value"),
    )
    assert limited["username"] is None
    assert limited["identity"] == "unverified"
    assert store.credentials("limited").token == "restricted-private-value"

    with pytest.raises(accounts.AccountError, match="HTTP 401") as error:
        store.connect(
            "https://forge.test",
            "bad",
            "pat",
            oauth.TokenGrant("rejected-private-value"),
        )
    assert "rejected-private-value" not in str(error.value)

    previous = store.target("work")
    for token in ["second-private-value", "restricted-private-value"]:
        with pytest.raises(accounts.AccountError, match="原连接保留"):
            store.connect(
                "https://forge.test",
                "work",
                "pat",
                oauth.TokenGrant(token),
                previous=previous,
            )
    assert store.credentials().token == "first-private-value"

    renewed = store.connect(
        "https://forge.test",
        "work",
        "pat",
        oauth.TokenGrant("renamed-private-value"),
        previous=previous,
    )
    assert renewed["username"] == "one-renamed"
    assert store.credentials().token == "renamed-private-value"
    assert len(vault.entries) == 2


def test_manifest_write_failure_preserves_old_grant(configured, monkeypatch):
    """OpenAI: Roll back a staged credential if committing its new profile fails."""
    store, vault = configured
    store.connect(
        "https://forge.test", "work", "pat", oauth.TokenGrant("first-private-value")
    )
    previous = store.target("work")
    old_save = store._save

    def fail_new_manifest(state):
        """OpenAI: Fail only the write that selects the replacement grant."""
        if state.profiles["work"].key != previous.key:
            raise OSError("simulated full disk")
        old_save(state)

    monkeypatch.setattr(store, "_save", fail_new_manifest)
    with pytest.raises(accounts.AccountError, match="无法读取或更新"):
        store.connect(
            "https://forge.test",
            "work",
            "pat",
            oauth.TokenGrant("renamed-private-value"),
            previous=previous,
        )
    assert store.credentials().token == "first-private-value"
    assert len(vault.entries) == 1
    assert json.loads(store.path.read_text(encoding="utf-8"))["retired"] == []


def test_concurrent_refresh_rotates_once(configured, monkeypatch):
    """OpenAI: Share a renewed OAuth token across processes using the same account lock."""
    store, vault = configured
    store.connect(
        "https://forge.test",
        "work",
        "oauth",
        oauth.TokenGrant("oauth-private-value", "old-refresh-value", time.time() - 1),
        client_id="public-client-id",
    )
    called = []

    def refresh(instance, client_id, token):
        """OpenAI: Return one newly rotated synthetic grant."""
        called.append((instance, client_id, token))
        return oauth.TokenGrant(
            "oauth-renewed-value", "new-refresh-value", time.time() + 3600
        )

    monkeypatch.setattr(oauth, "refresh", refresh)
    peer = accounts.Accounts(store.root, vault)
    with ThreadPoolExecutor(max_workers=2) as pool:
        snapshots = pool.map(
            lambda account_store: account_store.credentials(), [store, peer]
        )
        assert all(item.token == "oauth-renewed-value" for item in snapshots)
    assert called == [("https://forge.test", "public-client-id", "old-refresh-value")]


def test_binding_refuses_metadata_retargeting(configured):
    """OpenAI: Refuse to use a grant if the metadata points to an unexpected destination."""
    store, _vault = configured
    store.connect(
        "https://forge.test", "work", "pat", oauth.TokenGrant("first-private-value")
    )
    manifest = json.loads(store.path.read_text(encoding="utf-8"))
    manifest["profiles"][0]["instance"] = "https://other.test"
    store.path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(accounts.AccountError, match="凭据与账号连接不匹配"):
        store.credentials()


def test_pkce_callback_and_exchange(monkeypatch, caplog):
    """OpenAI: Exercise a real loopback callback with a mock browser and token endpoint."""
    monkeypatch.setattr(oauth, "CALLBACK_PORT", 0)
    authorize_query = {}
    with ThreadPoolExecutor(max_workers=1) as pool:
        callback_future = None

        def browser(url, *, new):
            """OpenAI: Mimic the browser callback from a different thread without credentials in its URL."""
            nonlocal callback_future
            assert urlsplit(url).path == "/base/login/oauth/authorize"
            assert new == 2
            authorize_query.update(parse_qs(urlsplit(url).query))
            callback = authorize_query["redirect_uri"][0]

            def redirect():
                """OpenAI: Send the authorized browser result to the loopback listener."""
                query = urlencode(
                    {
                        "state": authorize_query["state"][0],
                        "code": "private-authorization-code",
                    }
                )
                opener = build_opener(ProxyHandler({}))
                with pytest.raises(HTTPError) as invalid:
                    opener.open(f"{callback}?state=other&code=ignored", timeout=2)
                assert invalid.value.code == 400
                invalid.value.close()
                with opener.open(f"{callback}?{query}", timeout=2) as response:
                    assert response.status == 200
                    assert b"private-authorization-code" not in response.read()

            callback_future = pool.submit(redirect)
            return True

        def exchange(url, *, data, follow_redirects, **kwargs):
            """OpenAI: Check that the token endpoint receives the verifier and same redirect URI."""
            assert url == "https://forge.test/base/login/oauth/access_token"
            assert data["client_id"] == "client-id"
            assert data["redirect_uri"] == authorize_query["redirect_uri"][0]
            assert data["code"] == "private-authorization-code"
            assert follow_redirects is False
            challenge = base64.urlsafe_b64encode(
                hashlib.sha256(data["code_verifier"].encode("ascii")).digest()
            )
            assert authorize_query["code_challenge"] == [
                challenge.decode("ascii").rstrip("=")
            ]
            assert authorize_query["code_challenge_method"] == ["S256"]
            return httpx.Response(
                200, json={"access_token": "oauth-private-value", "expires_in": 3600}
            )

        monkeypatch.setattr(oauth.webbrowser, "open", browser)
        monkeypatch.setattr(oauth.httpx, "post", exchange)
        grant = oauth.authorize(
            "https://forge.test/base",
            "client-id",
            notice=lambda message: None,
            timeout=3,
        )
        callback_future.result()
    assert grant.access_token == "oauth-private-value"
    assert "private-authorization-code" not in caplog.text


def test_pat_cannot_prompt_noninteractive(monkeypatch):
    """OpenAI: Refuse non-terminal input before contacting getpass."""
    monkeypatch.setattr(account_cli.sys.stdin, "isatty", lambda: False)
    with pytest.raises(accounts.AccountError, match="本机交互式终端"):
        account_cli._pat()


@pytest.mark.skipif(
    sys.platform != "win32", reason="requires Windows Credential Manager"
)
def test_native_windows_vault_handles_rs256_sized_grants():
    """OpenAI: Store and delete realistic WinCred-sized grants and read the previous layout."""
    from keyring.backends.Windows import WinVaultKeyring

    from forgejo_mcp.windows_vault import WindowsVault

    service = f"llk-forgejo-mcp-test-{uuid.uuid4().hex}"
    old_key = uuid.uuid4().hex
    new_key = uuid.uuid4().hex
    vault = WindowsVault()
    legacy = WinVaultKeyring()
    grant = json.dumps(
        {
            "binding": [
                new_key,
                "https://forge.example:8443/subpath",
                "oauth",
                "public-client-id",
                100,
            ],
            "grant": {
                "access_token": "access." + "a" * 790,
                "refresh_token": "refresh." + "b" * 790,
                "expires_at": 1900000000,
            },
        }
    )
    try:
        legacy.set_password(service, old_key, "older-layout")
        vault.set_password(service, new_key, grant)
        assert vault.get_password(service, old_key) == "older-layout"
        assert vault.get_password(service, new_key) == grant
        assert vault.get_password(service, uuid.uuid4().hex) is None
        vault.set_password(service, old_key, grant)
        assert vault.get_password(service, old_key) == grant
    finally:
        for key in (old_key, new_key):
            vault.delete_password(service, key)
            assert vault.get_password(service, key) is None
