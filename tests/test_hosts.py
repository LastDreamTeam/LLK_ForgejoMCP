"""OpenAI: Verify idempotence and preservation of unrelated native host settings."""

import json
import tomllib
from pathlib import Path

import pytest

from forgejo_mcp import hosts


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    """OpenAI: Redirect every target to an isolated home and DSH profile."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    for variable in ("HERMES_HOME", "DSH_HOME", "DSH_PROFILE", "CODEX_HOME"):
        monkeypatch.delenv(variable, raising=False)
    return home


@pytest.mark.parametrize(
    ("host", "relative", "original", "other"),
    [
        (
            "cursor",
            ".cursor/mcp.json",
            '{"mcpServers":{"other":{"args":[]}}}',
            "mcpServers",
        ),
        (
            "antigravity",
            ".gemini/config/mcp_config.json",
            '{"mcpServers":{"other":{"args":[]}}}',
            "mcpServers",
        ),
        (
            "hermes",
            ".hermes/config.yaml",
            "# keep me\nmcp_servers:\n  other:\n    args: []\n",
            "mcp_servers",
        ),
        (
            "codex",
            ".codex/config.toml",
            "# keep me\n[mcp_servers.other]\nargs = []\n",
            "mcp_servers",
        ),
    ],
)
def test_host_updates_only_own_entry(fake_home, host, relative, original, other):
    """OpenAI: Keep surrounding values, allow a relocated install and avoid rewriting a no-op."""
    path = fake_home / relative
    path.parent.mkdir(parents=True)
    path.write_text(original, encoding="utf-8")
    command = "D:/Program Files/Forgejo/forgejo-mcp.exe"
    assert hosts.install(host, command) == (path, True)
    installed = path.read_bytes()
    assert hosts.install(host, command) == (path, False)
    assert path.read_bytes() == installed

    # OpenAI: Every format takes a new executable without creating a second server row.
    command = "/other path/forgejo-mcp"
    assert hosts.install(host, command) == (path, True)
    read = {"codex": tomllib.loads, "hermes": hosts._yaml_load}.get(host, json.loads)
    result = path.read_text(encoding="utf-8")
    servers = read(result)[other]
    assert servers["forgejo-mcp"]["command"] == command
    assert servers["forgejo-mcp"]["args"] == ["serve"]
    assert servers["other"]["args"] == []
    assert result.count("forgejo-mcp") == 2
    if host in {"codex", "hermes"}:
        assert "# keep me" in result


def test_dsh_insert_preserves_custom_tags(fake_home):
    """OpenAI: Insert one independent DSH row without removing existing tagged YAML."""
    profile = fake_home / ".dsh/profiles/desktop"
    profile.mkdir(parents=True)
    (profile / "package.json").write_text("{}", encoding="utf-8")
    path = profile / "cordis.patch.yml"
    path.write_text(
        "# keep me\n- insert:\n    - id: other\n      config:\n        cwd: !!js process.cwd()\n",
        encoding="utf-8",
    )
    command = "D:/Program Files/Forgejo/forgejo-mcp.exe"
    assert hosts.install("dsh", command) == (path, True)
    assert hosts.install("dsh", command, "desktop") == (path, False)
    assert hosts.install("dsh", "/different launcher/forgejo-mcp", "desktop") == (
        path,
        True,
    )
    result = path.read_text(encoding="utf-8")
    assert "# keep me" in result
    assert "!!js process.cwd()" in result
    patch = hosts._yaml_load(result)
    assert patch[0]["insert"][0]["id"] == "other"
    registered = patch[1]["insert"][0]
    assert registered["id"] == "mcp-forgejo-mcp"
    assert registered["name"] == "@deepseek-ai/dsh-mcp-client"
    assert registered["config"] == {
        "serverName": "forgejo-mcp",
        "transport": "stdio",
        "command": "/different launcher/forgejo-mcp",
        "args": ["serve"],
    }


def test_dsh_never_guesses_between_multiple_profiles(fake_home):
    """OpenAI: Prompt for the profile when current context has no reliable selection."""
    for name in ("desktop", "web"):
        profile = fake_home / ".dsh/profiles" / name
        profile.mkdir(parents=True)
        (profile / "package.json").write_text("{}", encoding="utf-8")
    with pytest.raises(hosts.HostError, match="--profile"):
        hosts.install("dsh", "/example/forgejo-mcp")
    assert not list(fake_home.rglob("cordis.patch.yml"))


@pytest.mark.parametrize(
    "original",
    [
        '{"mcpServers":{"forgejo-mcp":{"command":"/different/program"}}}',
        '{"mcpServers":{"duplicate":{},"duplicate":{}}}',
        '{"mcpServers": [invalid]}',
    ],
)
def test_json_conflict_or_parse_error_never_rewrites(fake_home, original):
    """OpenAI: Stop at an unrelated name collision or unsafe parse rather than dropping data."""
    path = fake_home / ".cursor/mcp.json"
    path.parent.mkdir()
    path.write_text(original, encoding="utf-8")
    with pytest.raises(hosts.HostError):
        hosts.install("cursor", "/example/forgejo-mcp")
    assert path.read_text(encoding="utf-8") == original


def test_native_plugin_retires_only_generated_codex_entry(fake_home, monkeypatch):
    """OpenAI: Register the release as a plugin and remove only its legacy stdio row."""
    path = fake_home / ".codex/config.toml"
    path.parent.mkdir()
    original = '# keep me\n[mcp_servers.other]\ncommand = "other"\nargs = []\n'
    command = "/installed/forgejo-mcp"
    path.write_text(original + hosts._snippet("codex", command), encoding="utf-8")

    invocations = []

    def run(arguments, **kwargs):
        """OpenAI: Record native Codex commands without accessing the release or real config."""
        invocations.append(arguments)
        return hosts.subprocess.CompletedProcess(arguments, 0)

    monkeypatch.setattr(hosts.shutil, "which", lambda program: program)
    monkeypatch.setattr(hosts, "version", lambda _package: "1.2.3")
    monkeypatch.setattr(hosts, "_launcher", lambda _explicit: command)
    monkeypatch.setattr(hosts.subprocess, "run", run)
    hosts._install_codex_plugin()
    assert invocations == [
        [
            "codex",
            "plugin",
            "marketplace",
            "add",
            hosts.CODEX_REPOSITORY,
            "--ref",
            "v1.2.3",
        ],
        ["codex", "plugin", "add", "forgejo-mcp@lastdreamteam-forgejo"],
    ]
    assert path.read_text(encoding="utf-8") == original
    hosts._retire_codex_stdio(command)
    assert path.read_text(encoding="utf-8") == original


def test_native_plugin_preserves_customized_codex_entry(fake_home):
    """OpenAI: Keep extra user options on an earlier stdio entry."""
    path = fake_home / ".codex/config.toml"
    path.parent.mkdir()
    original = (
        hosts._snippet("codex", "/installed/forgejo-mcp") + "startup_timeout_sec = 90\n"
    )
    path.write_text(original, encoding="utf-8")
    hosts._retire_codex_stdio("/installed/forgejo-mcp")
    assert path.read_text(encoding="utf-8") == original


def test_native_plugin_preserves_foreign_same_name_launcher(fake_home):
    """OpenAI: Keep a plain entry with the same basename from another installation."""
    path = fake_home / ".codex/config.toml"
    path.parent.mkdir()
    original = hosts._snippet("codex", "/other/forgejo-mcp")
    path.write_text(original, encoding="utf-8")
    hosts._retire_codex_stdio("/installed/forgejo-mcp")
    assert path.read_text(encoding="utf-8") == original
