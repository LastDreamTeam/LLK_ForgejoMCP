"""OpenAI: Install the same local stdio server using each host's native entry."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import sys
import sysconfig
import tempfile
import tomllib
from collections.abc import Mapping, MutableMapping
from io import StringIO
from pathlib import Path

from filelock import FileLock, Timeout
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

NAME = "forgejo-mcp"
HOSTS = ("codex", "antigravity", "cursor", "hermes", "dsh")
DSH_ID = f"mcp-{NAME}"
DSH_PLUGIN = "@deepseek-ai/dsh-mcp-client"
LAUNCH_ARGS = ["serve"]


class HostError(Exception):
    """OpenAI: A host configuration problem with a message safe to display."""


def register(subparsers: argparse._SubParsersAction) -> None:
    """OpenAI: Register install and show actions in the connector CLI."""
    parser = subparsers.add_parser("hosts", help="安装或查看宿主的原生 MCP 配置")
    actions = parser.add_subparsers(dest="host_action", required=True)
    for action, summary in (("install", "写入宿主配置"), ("show", "输出原生配置片段")):
        subparser = actions.add_parser(action, help=summary)
        subparser.add_argument("host", choices=HOSTS)
        subparser.add_argument(
            "--profile", help="DSH 的现有 profile，例如 desktop 或 web"
        )
        subparser.add_argument(
            "--command",
            dest="launcher",
            metavar="PATH",
            help="已安装 forgejo-mcp 的绝对路径",
        )
        subparser.set_defaults(handler=_run)


def _run(args: argparse.Namespace) -> int:
    """OpenAI: Dispatch host setup and report configuration status separately from discovery."""
    try:
        if args.profile and args.host != "dsh":
            raise HostError("--profile 适用于 dsh。")
        command = _launcher(args.launcher)
        if args.host_action == "show":
            print(_snippet(args.host, command), end="")
            return 0
        path, changed = install(args.host, command, args.profile)
    except (HostError, OSError, Timeout) as exc:
        if isinstance(exc, HostError):
            print(exc, file=sys.stderr)
        else:
            # OpenAI: Parser and filesystem exceptions can quote existing host settings.
            print("无法安全写入宿主配置。请检查配置文件和访问权限。", file=sys.stderr)
        print(
            f"可运行 forgejo-mcp hosts show {args.host} 查看原生配置片段。",
            file=sys.stderr,
        )
        return 1
    print(f"{'已更新' if changed else '已存在'} {NAME} 配置项于 {path}")
    print(f"请在宿主重新加载 MCP，并调用 {NAME} 的 forgejo_status 验证工具连通。")
    return 0


def _launcher(explicit: str | None) -> str:
    """OpenAI: Resolve the path of this installed connector, retaining a stable launcher symlink."""
    names = {"forgejo-mcp", "forgejo-mcp.exe"}
    candidate = explicit or sys.argv[0]
    invoked = Path(candidate).expanduser()
    if not explicit:
        # OpenAI: Installers on Windows commonly remove .exe from argv[0] before entry.
        if os.name == "nt" and invoked.name.lower() == NAME:
            invoked = invoked.with_suffix(".exe")
        if invoked.name.lower() not in names or not invoked.is_file():
            found = shutil.which(NAME)
            suffix = ".exe" if os.name == "nt" else ""
            invoked = (
                Path(found)
                if found
                else Path(sysconfig.get_path("scripts")) / (NAME + suffix)
            )
    if explicit and not invoked.is_absolute():
        raise HostError("--command 需要已安装 forgejo-mcp 的绝对路径。")
    if invoked.name.lower() not in names or not invoked.is_file():
        raise HostError("找不到已安装 forgejo-mcp 的启动文件。")
    if not os.access(invoked, os.X_OK):
        raise HostError("forgejo-mcp 启动器没有执行权限。")
    return str(invoked.absolute())


def _home(variable: str, fallback: Path) -> Path:
    """OpenAI: Resolve a host-specific home environment override when supplied."""
    value = os.environ.get(variable)
    return (Path(value).expanduser() if value else fallback).resolve()


def _dsh_path(profile: str | None, root: Path) -> Path:
    """OpenAI: Select a valid existing DSH profile without guessing among several."""
    profiles = root / "profiles"
    requested = profile or os.environ.get("DSH_PROFILE")
    if requested is None:
        available = [
            p.name for p in profiles.glob("*") if (p / "package.json").is_file()
        ]
        if len(available) == 1:
            requested = available[0]
    if not requested:
        raise HostError(
            "请通过 --profile 指定正在使用的 DSH profile，例如 desktop 或 web。"
        )
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", requested):
        raise HostError("DSH profile 名称无效。")
    profile_path = profiles / requested
    if not (
        (profile_path / "package.json").is_file()
        or (profile_path / "cordis.yml").is_file()
    ):
        raise HostError("找不到指定的 DSH profile，请先在 DSH 启动该 profile。")
    return profile_path / "cordis.patch.yml"


def install(host: str, command: str, profile: str | None = None) -> tuple[Path, bool]:
    """OpenAI: Install one connector entry and report whether it changed on disk."""
    home = Path.home()
    dsh_home = _home("DSH_HOME", home / ".dsh") if host == "dsh" else None
    if host == "dsh":
        assert dsh_home is not None
        path = _dsh_path(profile, dsh_home)
    else:
        destinations = {
            "codex": _home("CODEX_HOME", home / ".codex") / "config.toml",
            "antigravity": home / ".gemini" / "config" / "mcp_config.json",
            "cursor": home / ".cursor" / "mcp.json",
            "hermes": _home("HERMES_HOME", home / ".hermes") / "config.yaml",
        }
        path = destinations[host]
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    # OpenAI: A shared lock covers the entire read-modify-write between connector installs.
    with FileLock(str(path) + f".{NAME}.lock", timeout=10):
        original = path.read_bytes() if path.exists() else None
        try:
            source = original.decode("utf-8-sig") if original is not None else ""
        except UnicodeError:
            raise HostError("宿主配置不是 UTF-8。") from None
        if host == "codex":
            updated = _codex_update(source, command)
        elif host == "dsh":
            assert dsh_home is not None
            updated = _dsh_update(path, source, command, dsh_home)
        elif host == "hermes":
            updated = _hermes_update(source, command)
        else:
            updated = _json_update(source, command, host)
        if updated is not None:
            _atomic_write(path, original, updated)
        return path, updated is not None


def _atomic_write(path: Path, original: bytes | None, source: str) -> None:
    """OpenAI: Replace a config atomically after checking for concurrent host edits."""
    fd, name = tempfile.mkstemp(prefix=f".{NAME}-", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(source.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        current = path.read_bytes() if path.exists() else None
        if current != original:
            raise HostError("宿主配置刚被其他程序修改，请重试。")
        if current is not None:
            temp.chmod(stat.S_IMODE(path.stat().st_mode))
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _owned(entry: object) -> bool:
    """OpenAI: Recognize an existing connector stdio entry without adopting unrelated commands."""
    if not isinstance(entry, MutableMapping):
        return False
    command = entry.get("command")
    # OpenAI: Either Windows or POSIX paths may appear in a user-synced config.
    leaf = re.split(r"[/\\]", command)[-1].lower() if isinstance(command, str) else ""
    return (
        leaf in {"forgejo-mcp", "forgejo-mcp.exe"} and entry.get("args") == LAUNCH_ARGS
    )


def _upsert(container: MutableMapping, entry: dict) -> bool:
    """OpenAI: Update the connector's launcher and preserve user-defined host options."""
    if NAME not in container:
        container[NAME] = entry
        return True
    existing = container[NAME]
    if not _owned(existing):
        raise HostError(f"宿主已有名为 {NAME} 的其他配置，请先处理同名项。")
    if all(existing.get(key) == value for key, value in entry.items()):
        return False
    existing.update(entry)
    return True


def _entry(command: str, host: str) -> dict:
    """OpenAI: Build the native stdio record with an executable and no credential fields."""
    result = {"command": command, "args": LAUNCH_ARGS.copy()}
    if host == "cursor":
        result["type"] = "stdio"
    return result


def _pairs(pairs: list[tuple[str, object]]) -> dict:
    """OpenAI: Reject duplicate JSON keys to avoid dropping any entries on write."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise HostError("宿主 JSON 配置包含重复的键，已保留原文件。")
        result[key] = value
    return result


def _json_config(source: str) -> MutableMapping:
    """OpenAI: Parse the JSON map while keeping parser detail out of diagnostics."""
    try:
        result = json.loads(source, object_pairs_hook=_pairs) if source.strip() else {}
    except ValueError:
        raise HostError("无法读取宿主 JSON 配置，已保留原文件。") from None
    if not isinstance(result, MutableMapping):
        raise HostError("宿主 JSON 配置需要根对象。")
    return result


def _json_update(source: str, command: str, host: str) -> str | None:
    """OpenAI: Add one Cursor or Antigravity entry under its native mcpServers map."""
    config = _json_config(source)
    entries = config.setdefault("mcpServers", {})
    if not isinstance(entries, MutableMapping):
        raise HostError("宿主配置的 mcpServers 需要是对象。")
    return (
        json.dumps(config, indent=2, ensure_ascii=False) + "\n"
        if _upsert(entries, _entry(command, host))
        else None
    )


def _codex_config(source: str) -> dict:
    """OpenAI: Read the native Codex document without printing existing settings."""
    try:
        return tomllib.loads(source)
    except tomllib.TOMLDecodeError:
        raise HostError("无法读取 Codex TOML 配置，已保留原文件。") from None


def _codex_update(source: str, command: str) -> str | None:
    """OpenAI: Edit the Codex MCP table while retaining the rest of the native TOML."""
    config = _codex_config(source)
    servers = config.setdefault("mcp_servers", {})
    if not isinstance(servers, MutableMapping):
        raise HostError("Codex 配置的 mcp_servers 需要是表。")
    existing = NAME in servers
    if not _upsert(servers, _entry(command, "codex")):
        return None
    if not existing:
        replacement = source + ("\n\n" if source else "") + _snippet("codex", command)
    else:
        # OpenAI: The installer owns this table's command assignment. Restrict the edit to
        # an ordinary table and require the result to match the full parsed document.
        table = re.search(
            r'^[ \t]*\[mcp_servers[ \t]*\.[ \t]*(?:forgejo-mcp|"forgejo-mcp"|\'forgejo-mcp\')[ \t]*\][^\n]*\n'
            r"(?P<body>(?:(?!^[ \t]*\[)[\s\S])*)",
            source,
            re.MULTILINE,
        )
        if table is None:
            raise HostError("该 Codex 条目需要在客户端中手动更新。")
        start, end = table.span("body")
        body, replacements = re.subn(
            r'^(?P<key>[ \t]*command[ \t]*=[ \t]*)(?:"(?:[^"\\\n]|\\.)*"|\'[^\'\n]*\')',
            lambda match: match["key"] + json.dumps(command, ensure_ascii=False),
            source[start:end],
            count=1,
            flags=re.MULTILINE,
        )
        if not replacements:
            raise HostError("该 Codex 条目需要在客户端中手动更新。")
        replacement = source[:start] + body + source[end:]
    if _codex_config(replacement) != config:
        raise HostError("该 Codex 配置需要在客户端中手动合并。")
    return replacement


def _yaml() -> YAML:
    """OpenAI: Preserve comments, scalar styles and non-Python tags in host YAML."""
    parser = YAML(typ="rt")
    parser.preserve_quotes = True
    return parser


def _yaml_load(source: str) -> object:
    """OpenAI: Parse host YAML without constructing arbitrary Python objects."""
    try:
        return _yaml().load(source)
    except YAMLError:
        raise HostError("无法读取宿主 YAML 配置，已保留原文件。") from None


def _yaml_dump(config: object) -> str:
    """OpenAI: Serialize a host config or snippet with stable formatting."""
    stream = StringIO()
    _yaml().dump(config, stream)
    return stream.getvalue()


def _hermes_update(source: str, command: str) -> str | None:
    """OpenAI: Configure the current Hermes home with its native MCP map."""
    config = _yaml_load(source)
    if config is None:
        config = {}
    if not isinstance(config, MutableMapping):
        raise HostError("Hermes YAML 配置需要根对象。")
    entries = config.setdefault("mcp_servers", {})
    if not isinstance(entries, MutableMapping):
        raise HostError("Hermes 配置的 mcp_servers 需要是对象。")
    return _yaml_dump(config) if _upsert(entries, _entry(command, "hermes")) else None


def _dsh_entry(command: str) -> dict:
    """OpenAI: Construct a profile patch row for the bundled DSH MCP client."""
    return {
        "id": DSH_ID,
        "name": DSH_PLUGIN,
        "config": {"serverName": NAME, "transport": "stdio", **_entry(command, "dsh")},
    }


def _dsh_rows(tree: object) -> list[Mapping]:
    """OpenAI: Find DSH registrations by row id or server namespace across patch shapes."""
    matches = []
    stack = [tree]
    visited = set()
    while stack:
        node = stack.pop()
        if id(node) in visited:
            continue
        visited.add(id(node))
        if isinstance(node, Mapping):
            if (
                node.get("id") == DSH_ID
                or node.get("serverName") == NAME
                or (
                    isinstance(node.get("servers"), Mapping) and NAME in node["servers"]
                )
            ):
                matches.append(node)
                continue
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return matches


def _dsh_update(path: Path, source: str, command: str, root: Path) -> str | None:
    """OpenAI: Register one DSH plugin row in the profile's own native patch layer."""
    for other_path in (root / "cordis.patch.yml", path.with_name("cordis.yml")):
        if other_path.is_file() and _dsh_rows(
            _yaml_load(other_path.read_text(encoding="utf-8-sig"))
        ):
            raise HostError(f"DSH 另有名为 {NAME} 的配置项，请先在现有配置中核对。")
    patch = _yaml_load(source)
    if patch is None:
        patch = []
    if not isinstance(patch, list):
        raise HostError("DSH 的 cordis.patch.yml 需要 Cordis 补丁列表。")
    matches = _dsh_rows(patch)
    if matches:
        existing = matches[0]
        config = existing.get("config")
        if (
            len(matches) != 1
            or existing.get("id") != DSH_ID
            or existing.get("name") != DSH_PLUGIN
            or not _owned(config)
            or config.get("serverName") != NAME
            or config.get("transport") != "stdio"
        ):
            raise HostError(f"DSH 已有名为 {NAME} 的其他配置，请先处理同名项。")
        if config.get("command") == command:
            return None
        config["command"] = command
        return _yaml_dump(patch)
    # OpenAI: A distinct insert operation leaves all earlier Cordis operations intact.
    patch.append({"insert": [_dsh_entry(command)]})
    return _yaml_dump(patch)


def _snippet(host: str, command: str) -> str:
    """OpenAI: Render only the entry needed for a native manual merge."""
    entry = _entry(command, host)
    if host in {"antigravity", "cursor"}:
        return (
            json.dumps({"mcpServers": {NAME: entry}}, indent=2, ensure_ascii=False)
            + "\n"
        )
    if host == "codex":
        # OpenAI: JSON's quoted strings and string arrays are compatible TOML here.
        return f'[mcp_servers.{NAME}]\ncommand = {json.dumps(command, ensure_ascii=False)}\nargs = ["serve"]\n'
    if host == "hermes":
        return _yaml_dump({"mcp_servers": {NAME: entry}})
    return _yaml_dump([{"insert": [_dsh_entry(command)]}])
