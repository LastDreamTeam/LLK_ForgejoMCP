"""Forgejo's public OAuth client and loopback authorization callback."""

import base64
import hashlib
import hmac
import math
import secrets
import socket
import sys
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

CALLBACK_HOST = "127.0.0.1"
CALLBACK_PORT = 47829
CALLBACK_PATH = "/callback"
CALLBACK_URI = f"http://{CALLBACK_HOST}:{CALLBACK_PORT}{CALLBACK_PATH}"


class AccountError(RuntimeError):
    """OpenAI: A safe account failure suitable for displaying to a user."""


@dataclass(frozen=True)
class TokenGrant:
    """OpenAI: Credential material that belongs in the local vault."""

    access_token: str = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    expires_at: float | None = None


class CallbackServer(HTTPServer):
    """OpenAI: Receive one state-validated authorization result on loopback."""

    allow_reuse_address = sys.platform != "win32"
    code: str | None = None
    denied = False

    def __init__(self, state: str):
        """OpenAI: Bind the registered callback address before opening the browser."""
        self.state = state
        super().__init__((CALLBACK_HOST, CALLBACK_PORT), CallbackHandler)
        self.callback_uri = f"http://{CALLBACK_HOST}:{self.server_port}{CALLBACK_PATH}"

    def server_bind(self) -> None:
        """OpenAI: Prevent another Windows server from sharing the callback port."""
        if sys.platform == "win32":
            # OpenAI: Windows SO_REUSEADDR may permit simultaneous listeners on the same port.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def get_request(self):
        """OpenAI: Keep an incomplete browser connection from blocking the callback."""
        connection, address = super().get_request()
        connection.settimeout(2)
        return connection, address

    def handle_error(self, request, client_address):
        """OpenAI: Skip socket tracebacks and their request context."""


class CallbackHandler(BaseHTTPRequestHandler):
    """OpenAI: Validate the loopback host, callback path and per-attempt state."""

    server: CallbackServer

    def log_message(self, format, *args):
        """OpenAI: Suppress the request log because the callback query carries a code."""

    def _message(self, status: int, message: str) -> None:
        """OpenAI: Return a static response with no reference to credentials or query data."""
        data = message.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        """OpenAI: Capture only the browser response for the current login attempt."""
        try:
            request = urlsplit(self.path)
            query = parse_qs(request.query, max_num_fields=12)
        except ValueError:
            self._message(400, "Invalid OAuth callback.")
            return

        states = query.get("state", [])
        codes = query.get("code", [])
        # OpenAI: Mismatched or unrelated requests leave the pending login intact.
        if (
            self.headers.get_all("Host")
            != [f"{CALLBACK_HOST}:{self.server.server_port}"]
            or request.scheme
            or request.netloc
            or request.path != CALLBACK_PATH
            or len(states) != 1
            or not hmac.compare_digest(
                states[0].encode("utf-8"), self.server.state.encode("ascii")
            )
        ):
            self._message(400, "Invalid OAuth callback.")
        elif len(codes) == 1 and codes[0] and "error" not in query:
            self.server.code = codes[0]
            self._message(
                200, "Forgejo authorization received. Return to the local terminal."
            )
        elif "error" in query:
            self.server.denied = True
            self._message(
                400,
                "Forgejo did not authorize the application. Return to the local terminal.",
            )
        else:
            self._message(
                400, "Forgejo callback did not contain an authorization code."
            )


def _exchange(instance: str, payload: dict[str, str], stage: str) -> TokenGrant:
    """OpenAI: Exchange or refresh a Forgejo grant without exposing request or response data."""
    try:
        # OpenAI: Redirects can change the destination of a request carrying a grant.
        response = httpx.post(
            f"{instance}/login/oauth/access_token",
            data=payload,
            headers={"Accept": "application/json"},
            timeout=15,
            follow_redirects=False,
        )
    except httpx.TimeoutException:
        raise AccountError(
            f"OAuth {stage}超时。浏览器已无需操作，请检查连接器到 Forgejo 的网络。"
        ) from None
    except httpx.RequestError:
        raise AccountError(
            f"OAuth {stage}失败，连接器无法访问 Forgejo 的令牌端点。"
        ) from None

    status_code = response.status_code
    if not response.is_success:
        hint = (
            "请核对 OAuth 应用为公开客户端、Client ID 和回调 URI。"
            if payload["grant_type"] == "authorization_code"
            else "请检查登录是否仍有效，必要时重新登录。"
        )
        raise AccountError(
            f"OAuth {stage}被 Forgejo 拒绝（HTTP {status_code}）。{hint}"
        )

    try:
        data = response.json()
        access_token = data["access_token"]
        refresh_token = data.get("refresh_token", payload.get("refresh_token"))
        expires = data.get("expires_in")
        if (
            not is_token(access_token)
            or (refresh_token is not None and not is_token(refresh_token))
            or (
                expires is not None
                and (
                    type(expires) not in (int, float)
                    or not math.isfinite(expires)
                    or expires <= 0
                )
            )
        ):
            raise ValueError
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        raise AccountError(f"OAuth {stage}失败，Forgejo 返回的令牌响应无效。") from None
    return TokenGrant(
        access_token,
        refresh_token,
        time.time() + expires if expires is not None else None,
    )


def is_token(value: object) -> bool:
    """OpenAI: Check that a credential can be used as an ASCII HTTP header value."""
    return (
        isinstance(value, str)
        and bool(value)
        and all("!" <= char <= "~" for char in value)
    )


def authorize(
    instance: str,
    client_id: str,
    *,
    notice: Callable[[str], None],
    timeout: float = 180,
) -> TokenGrant:
    """OpenAI: Open Forgejo's authorization page and exchange a public-client PKCE code."""
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    # OpenAI: Forgejo checks this S256 challenge against the verifier kept in this process.
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .decode("ascii")
        .rstrip("=")
    )
    try:
        server = CallbackServer(state)
    except OSError:
        raise AccountError(
            f"OAuth 无法监听 {CALLBACK_URI}。请结束占用此端口的登录进程后重试。"
        ) from None

    with server:
        query = urlencode(
            {
                "client_id": client_id,
                "redirect_uri": server.callback_uri,
                "response_type": "code",
                "code_challenge_method": "S256",
                "code_challenge": challenge,
                "state": state,
            }
        )
        try:
            opened = webbrowser.open(f"{instance}/login/oauth/authorize?{query}", new=2)
        except (webbrowser.Error, OSError):
            opened = False
        if not opened:
            raise AccountError(
                "OAuth 无法打开本机浏览器。请在能启动浏览器的桌面会话中执行登录。"
            )
        notice("已打开 Forgejo 授权页。请核对当前网页账号后授权，等待本机回调。")
        deadline = time.monotonic() + timeout
        while not server.code and not server.denied and time.monotonic() < deadline:
            server.timeout = min(1, max(0, deadline - time.monotonic()))
            server.handle_request()
        if server.denied:
            raise AccountError(
                "浏览器已返回，Forgejo 未授权此应用。请在浏览器中重新确认授权。"
            )
        if not server.code:
            raise AccountError(
                "未收到 OAuth 浏览器回调。请检查浏览器能否访问 Forgejo，并在运行命令的同一台设备完成授权。"
            )

    return _exchange(
        instance,
        {
            "client_id": client_id,
            "grant_type": "authorization_code",
            "code": server.code,
            "redirect_uri": server.callback_uri,
            "code_verifier": verifier,
        },
        "换取令牌",
    )


def refresh(instance: str, client_id: str, token: str) -> TokenGrant:
    """OpenAI: Refresh only the selected account's grant at its registered Forgejo instance."""
    return _exchange(
        instance,
        {"client_id": client_id, "grant_type": "refresh_token", "refresh_token": token},
        "续期",
    )
