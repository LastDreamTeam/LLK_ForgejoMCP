"""Read-only diagnostics through the installed MCP transport."""

import argparse
import os
import re
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult

from .accounts import normalize_instance

SESSION_ENV = {
    "APPDATA",
    "FORGEJO_MCP_DATA_DIR",
    "LOCALAPPDATA",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
}


class DiagnosticError(Exception):
    """An error message safe to print in a local terminal."""


@asynccontextmanager
async def connector_session() -> AsyncIterator[ClientSession]:
    """OpenAI: Start a fresh stdio process using the current connector installation."""
    # OpenAI: The SDK only forwards a small default environment. Pass the keychain
    # session and network settings explicitly so the probe uses the caller's route.
    env = {key: val for key, val in os.environ.items() if key.upper() in SESSION_ENV}
    parameters = StdioServerParameters(
        command=sys.executable, args=["-m", "forgejo_mcp", "serve"], env=env
    )
    async with (
        stdio_client(parameters) as (reader, writer),
        ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=30)) as session,
    ):
        await session.initialize()
        yield session


def _payload(result: CallToolResult, operation: str) -> dict[str, Any]:
    """OpenAI: Return successful structured data without echoing repository contents."""
    if result.isError:
        raise DiagnosticError(f"{operation}失败{_safe_status(result)}。请在宿主里查看工具错误。")
    if not isinstance(result.structuredContent, dict):
        raise DiagnosticError(f"{operation}未返回结构化 MCP 数据。")
    return result.structuredContent


def _account_payload(result: CallToolResult, operation: str, alias: str) -> Any:
    """OpenAI: Confirm the API call used the expected alias before accepting its data."""
    payload = _payload(result, operation)
    if payload.get("account") != alias:
        raise DiagnosticError(f"{operation}使用了意外的账号别名。")
    return payload.get("data")


def _safe_status(result: CallToolResult) -> str:
    """OpenAI: Extract a known HTTP status without copying tool error text."""
    for entry in result.content:
        match = re.search(r"\bHTTP\s+([45][0-9]{2})\b", getattr(entry, "text", ""))
        if match:
            return f"（HTTP {match[1]}）"
    return ""


async def _probe_instance(value: str) -> int:
    """OpenAI: Probe the API and discovery document without Forgejo credentials."""
    instance = normalize_instance(value)
    failures = 0
    async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
        for name, path in (
            ("Forgejo API", "/api/v1/version"),
            ("Forgejo OAuth 发现", "/.well-known/openid-configuration"),
        ):
            try:
                response = await client.get(instance + path)
            except httpx.RequestError:
                print(f"{name}：网络或 TLS 连接失败。")
                failures += 1
                continue
            print(f"{name}：HTTP {response.status_code}")
            failures += int(response.status_code != 200)
    return int(failures > 0)


async def doctor(instance: str | None) -> int:
    """OpenAI: Report MCP handshake, tool registration, and current account state."""
    try:
        async with connector_session() as session:
            tools = await session.list_tools()
            status = _payload(await session.call_tool("forgejo_status"), "读取账号状态")
    except ExceptionGroup as exc:
        raise DiagnosticError("MCP 子进程握手或状态读取失败。请核对安装环境。") from exc
    print(f"stdio MCP 握手通过，发现 {len(tools.tools)} 个工具。")
    active = status.get("active")
    print(f"Forgejo 当前账号：{active['alias']}" if active else "Forgejo 当前账号：未选择。")
    return await _probe_instance(instance) if instance else 0


def _repo(value: str) -> tuple[str, str]:
    """OpenAI: Parse the owner and repository name without accepting a URL."""
    parts = value.split("/")
    if len(parts) != 2 or any(not part or part in {".", ".."} for part in parts):
        raise DiagnosticError("仓库参数应为 owner/name。")
    return parts[0], parts[1]


async def _verify_reads(
    session: ClientSession,
    alias: str,
    method: str,
    allowed: tuple[str, str],
    denied: tuple[str, str],
    issue: int | None,
    pull: int | None,
) -> None:
    """OpenAI: Select a profile, then verify access using its explicit alias."""
    _payload(await session.call_tool("forgejo_select_account", {"alias": alias}), "切换账号")
    status = _payload(await session.call_tool("forgejo_status"), "读取切换结果")
    active = status.get("active")
    if not isinstance(active, dict) or active.get("alias") != alias or active.get("method") != method:
        raise DiagnosticError(f"{method.upper()} 账号选择结果与预期不符。")

    # OpenAI: Carry the alias on every business call so another host cannot change
    # the credential used by this check between selecting and reading the fixture.
    allowed_args = {"account": alias, "owner": allowed[0], "repo": allowed[1]}
    result = await session.call_tool("forgejo_get_repository", allowed_args)
    repo = _account_payload(result, "读取有权仓库", alias)
    if not isinstance(repo, dict) or repo.get("private") is not True:
        raise DiagnosticError("有权仓库必须是私有仓库。")
    for tool, label in (
        ("forgejo_list_issues", "读取 Issue 列表"),
        ("forgejo_list_pull_requests", "读取 PR 列表"),
    ):
        _account_payload(await session.call_tool(tool, allowed_args), label, alias)
    if issue is not None:
        _account_payload(
            await session.call_tool("forgejo_get_issue", {**allowed_args, "number": issue}),
            "读取指定 Issue",
            alias,
        )
    if pull is not None:
        _account_payload(
            await session.call_tool("forgejo_get_pull_request", {**allowed_args, "number": pull}),
            "读取指定 PR",
            alias,
        )
    denied_result = await session.call_tool(
        "forgejo_get_repository", {"account": alias, "owner": denied[0], "repo": denied[1]}
    )
    status_text = _safe_status(denied_result)
    if not denied_result.isError or status_text not in {"（HTTP 403）", "（HTTP 404）"}:
        raise DiagnosticError(f"{method.upper()} 无权仓库的预期响应为 HTTP 403 或 HTTP 404。")
    print(f"{method.upper()}：已切换，私有仓库、Issue 和 PR 读取成功，无权仓库返回{status_text}。")


async def verify(args: argparse.Namespace) -> int:
    """OpenAI: Verify both login methods against the supplied instance fixtures."""
    allowed, denied = _repo(args.allow), _repo(args.deny)
    if tuple(part.casefold() for part in allowed) == tuple(part.casefold() for part in denied):
        raise DiagnosticError("请输入两个不同的私有仓库。")
    if args.oauth == args.pat:
        raise DiagnosticError("请输入不同的 OAuth 和 PAT 账号别名。")
    try:
        async with connector_session() as session:
            listing = _payload(await session.call_tool("forgejo_accounts"), "读取账号列表")
            aliases = {item["alias"]: item for item in listing["accounts"]}
            oauth, pat = aliases.get(args.oauth), aliases.get(args.pat)
            if (
                not oauth or not pat or oauth["method"] != "oauth" or pat["method"] != "pat"
                or oauth["instance"] != pat["instance"]
            ):
                raise DiagnosticError("请选择同一实例下的 OAuth 与 PAT 账号。")
            for alias, method in ((args.oauth, "oauth"), (args.pat, "pat")):
                await _verify_reads(session, alias, method, allowed, denied, args.issue, args.pr)
    except ExceptionGroup as exc:
        diagnostic_errors = exc.subgroup(DiagnosticError)
        if diagnostic_errors is not None:
            error = diagnostic_errors.exceptions[0]
            while isinstance(error, ExceptionGroup):
                error = error.exceptions[0]
            raise error from None
        raise DiagnosticError("MCP 子进程连接失败，实体验证未完成。") from exc
    return 0
