"""Interactive, local account management commands."""

import argparse
import getpass
import json
import sys
import warnings

from . import oauth
from .accounts import AccountError, Accounts, normalize_instance, validate_alias


def _prompt(label: str) -> str:
    """OpenAI: Request non-secret setup information from a human terminal."""
    _require_terminal()
    return input(label).strip()


def _require_terminal() -> None:
    """OpenAI: Keep browser, confirmation and credential prompts on an interactive terminal."""
    if not sys.stdin.isatty():
        raise AccountError("请在本机交互式终端执行此命令。")


def _pat() -> oauth.TokenGrant:
    """OpenAI: Read a PAT with echo disabled and reject terminal fallback input."""
    _require_terminal()
    try:
        with warnings.catch_warnings():
            # OpenAI: getpass may fall back to visible input if echo cannot be disabled.
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass("Forgejo 访问令牌（输入不回显）：").strip()
    except getpass.GetPassWarning:
        raise AccountError(
            "当前终端无法隐藏访问令牌。请使用本机交互式终端重试。"
        ) from None
    if not oauth.is_token(token):
        raise AccountError("访问令牌为空或包含无效字符。")
    return oauth.TokenGrant(token)


def _authorize(
    instance: str, previous: str | None = None
) -> tuple[str, oauth.TokenGrant]:
    """OpenAI: Collect the public Client ID and launch browser authorization."""
    _require_terminal()
    print(
        f"在 {instance}/user/settings/applications 创建 OAuth2 应用。", file=sys.stderr
    )
    print(
        f"应用名称可填 LLK Forgejo MCP，重定向 URI 填 {oauth.CALLBACK_URI}。取消勾选「机密客户端」。",
        file=sys.stderr,
    )
    if previous is not None:
        client_id = _prompt("OAuth Client ID（回车沿用当前应用）：") or previous
    else:
        client_id = _prompt("OAuth Client ID：")
    if not client_id or len(client_id) > 256 or not oauth.is_token(client_id):
        raise AccountError("请输入有效的 OAuth Client ID。")
    grant = oauth.authorize(
        instance,
        client_id,
        notice=lambda message: print(message, file=sys.stderr, flush=True),
    )
    return client_id, grant


def _show(payload: dict) -> None:
    """OpenAI: Print public account information only."""
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _add(args: argparse.Namespace) -> None:
    """OpenAI: Add a distinct account and prompt privately for the selected auth method."""
    _require_terminal()
    accounts = Accounts()
    instance = normalize_instance(
        args.instance or _prompt("Forgejo 地址（含端口及子路径，如有）：")
    )
    alias = args.alias or _prompt("账号别名：")
    validate_alias(alias)
    if any(item["alias"] == alias for item in accounts.list()["accounts"]):
        raise AccountError("该别名已存在，更新凭据请使用 accounts login <别名>。")
    method = (
        args.method
        or _prompt("登录方式 [oauth/pat]（默认 oauth）：").lower()
        or "oauth"
    )
    if method == "oauth":
        client_id, grant = _authorize(instance)
    elif method == "pat":
        client_id, grant = None, _pat()
    else:
        raise AccountError("登录方式须为 oauth 或 pat。")
    _show(accounts.connect(instance, alias, method, grant, client_id=client_id))


def _login(args: argparse.Namespace) -> None:
    """OpenAI: Rotate the selected profile's grant after checking its existing account binding."""
    _require_terminal()
    accounts = Accounts()
    profile = accounts.target(args.alias)
    print(f"正在重新连接 {profile.alias}（{profile.instance}）。", file=sys.stderr)
    if profile.method == "oauth":
        client_id, grant = _authorize(profile.instance, profile.client_id)
    else:
        client_id, grant = None, _pat()
    _show(
        accounts.connect(
            profile.instance,
            profile.alias,
            profile.method,
            grant,
            client_id=client_id,
            previous=profile,
        )
    )


def _remove(args: argparse.Namespace) -> None:
    """OpenAI: Confirm and disconnect a single local profile."""
    accounts = Accounts()
    profile = accounts.target(args.alias)
    confirm = _prompt(f"移除本机账号 {profile.alias}？输入该别名确认：")
    if confirm != profile.alias:
        raise AccountError("已取消移除。")
    _show(accounts.remove(profile.alias, previous=profile))


def register(subparsers) -> None:
    """OpenAI: Register account listing, selection and private management commands with the main CLI."""
    accounts = subparsers.add_parser("accounts", help="查看和管理本机 Forgejo 账号")
    verbs = accounts.add_subparsers(dest="account_command", required=True)

    listing = verbs.add_parser("list", help="列出本机已保存账号")
    listing.set_defaults(handler=lambda args: _show(Accounts().list()))

    status = verbs.add_parser("status", help="查看当前账号")
    status.set_defaults(handler=lambda args: _show(Accounts().status()))

    add = verbs.add_parser("add", help="添加账号并登录")
    add.add_argument("--instance", help="Forgejo 基础地址")
    add.add_argument("--alias", help="账号别名")
    add.add_argument("--method", choices=("oauth", "pat"), help="登录方式")
    add.set_defaults(handler=_add)

    use = verbs.add_parser("use", help="切换当前账号")
    use.add_argument("alias", help="账号别名")
    use.set_defaults(handler=lambda args: _show(Accounts().select(args.alias)))

    rename = verbs.add_parser("rename", help="更新账号别名")
    rename.add_argument("alias", help="原账号别名")
    rename.add_argument("new_alias", help="新账号别名")
    rename.set_defaults(
        handler=lambda args: _show(Accounts().rename(args.alias, args.new_alias))
    )

    login = verbs.add_parser("login", help="重新授权 OAuth 或更新 PAT")
    login.add_argument("alias", help="账号别名")
    login.set_defaults(handler=_login)

    remove = verbs.add_parser("remove", help="删除本机账号连接和凭据")
    remove.add_argument("alias", help="账号别名")
    remove.set_defaults(handler=_remove)
