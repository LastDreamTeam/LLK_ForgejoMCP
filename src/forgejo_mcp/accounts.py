"""Local account metadata, native credential storage and account-bound requests."""

import json
import math
import os
import re
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

import httpx
from filelock import FileLock, Timeout
from platformdirs import user_data_path

from . import oauth
from .oauth import AccountError

APP_NAME = "llk-forgejo-mcp"


class Vault(Protocol):
    """OpenAI: Credential storage interface implemented by the native keyring backend."""

    def get_password(self, service: str, key: str) -> str | None:
        """OpenAI: Retrieve the value for a connector-owned credential key."""

    def set_password(self, service: str, key: str, value: str) -> None:
        """OpenAI: Persist the grant in the OS credential store."""

    def delete_password(self, service: str, key: str) -> None:
        """OpenAI: Remove the selected credential key from the OS store."""


@dataclass(frozen=True)
class Profile:
    """OpenAI: Persist account routing and identity metadata outside the repository."""

    alias: str
    instance: str
    method: str
    key: str
    client_id: str | None
    user_id: int | None
    username: str | None

    def public(self) -> dict:
        """OpenAI: Publish account information without the vault reference or credential."""
        return {
            "alias": self.alias,
            "instance": self.instance,
            "method": self.method,
            "username": self.username,
            "identity": "verified" if self.user_id is not None else "unverified",
        }


@dataclass(frozen=True)
class Credentials:
    """OpenAI: Snapshot the selected profile for one operation."""

    instance: str
    alias: str
    method: str
    token: str = field(repr=False)


@dataclass
class State:
    """OpenAI: Keep the active alias and cleanup queue alongside the saved profiles."""

    active: str | None = None
    profiles: dict[str, Profile] = field(default_factory=dict)
    retired: set[str] = field(default_factory=set)


def _native_vault() -> Vault:
    """OpenAI: Choose the platform's native vault explicitly, with no plaintext fallback."""
    try:
        # OpenAI: Third-party keyring backends can store plaintext, so select a vetted backend directly.
        if sys.platform == "win32":
            from .windows_vault import WindowsVault

            return WindowsVault()
        if sys.platform == "darwin":
            from keyring.backends.macOS import Keyring

            return Keyring()
        if sys.platform.startswith("linux"):
            from keyring.backends.SecretService import Keyring

            return Keyring()
    except (ImportError, RuntimeError, OSError):
        raise AccountError(
            "无法启动本机凭据库，请确认系统凭据库已安装并解锁。"
        ) from None
    raise AccountError("当前系统没有此连接器支持的原生凭据库。")


def data_directory() -> Path:
    """OpenAI: Resolve the per-user metadata directory, with an absolute override for isolated use."""
    override = os.environ.get("FORGEJO_MCP_DATA_DIR")
    if override:
        path = Path(override).expanduser()
        if not path.is_absolute():
            raise AccountError("FORGEJO_MCP_DATA_DIR 必须是用户私有目录的绝对路径。")
        return path
    return user_data_path(APP_NAME, appauthor=False)


def normalize_instance(value: str) -> str:
    """OpenAI: Validate an instance origin and optional deployment subpath."""
    try:
        value = value.strip().rstrip("/")
        parsed = urlsplit(value)
        if (
            not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or any(
                char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value
            )
            or any(char in value for char in "\\?#")
            or "%" in parsed.netloc
            or parsed.port == 0
            or (
                parsed.scheme != "https"
                and not (
                    parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1"}
                )
            )
        ):
            raise ValueError
        return str(httpx.URL(value)).rstrip("/")
    except (ValueError, httpx.InvalidURL):
        raise AccountError(
            "请输入 Forgejo 基础地址，使用 HTTPS，可包含端口和部署子路径。HTTP 仅支持本机回环。"
        ) from None


def validate_alias(alias: str) -> None:
    """OpenAI: Require an alias that can be shown and entered unambiguously."""
    if not re.fullmatch(r"[^\W_][\w.-]{0,63}", alias):
        raise AccountError(
            "账号别名须以字母或数字开头，可使用字母、数字、下划线、点和连字符，最长 64 字符。"
        )


def _key_valid(key: str) -> bool:
    """OpenAI: Restrict vault access to connector-generated credential keys."""
    return bool(re.fullmatch(r"[a-f0-9]{32}", key))


def authorization_header(method: str, token: str) -> str:
    """OpenAI: Use the authorization scheme defined by Forgejo for each credential type."""
    scheme = "token" if method == "pat" else "Bearer"
    return f"{scheme} {token}"


def _identity(instance: str, method: str, token: str) -> tuple[int | None, str | None]:
    """OpenAI: Check a grant with Forgejo and allow a recognized PAT without user scope."""
    try:
        response = httpx.get(
            f"{instance}/api/v1/user",
            headers={
                "Accept": "application/json",
                "Authorization": authorization_header(method, token),
            },
            timeout=15,
            follow_redirects=False,
        )
    except httpx.TimeoutException:
        raise AccountError(
            "连接器查询 Forgejo API 身份超时。请检查连接器到实例的网络。"
        ) from None
    except httpx.RequestError:
        raise AccountError("连接器无法访问 Forgejo API 身份端点。") from None

    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code == 200 and isinstance(body, dict):
        user_id = body.get("id")
        username = body.get("login")
        # OpenAI: A malformed upstream must not echo the credential into public status.
        if (
            type(user_id) is int
            and user_id > 0
            and isinstance(username, str)
            and username
            and token not in username
        ):
            return user_id, username

    if method == "pat" and response.status_code == 403 and isinstance(body, dict):
        message = body.get("message")
        # OpenAI: Forgejo issues this denial after recognizing the token and checking its scope.
        # OpenAI: A generic 403 could be a proxy, a disabled account or another access error.
        if isinstance(message, str) and re.fullmatch(
            r"token does not have at least one of required scope\(s\): \[(?:read|write):user\]",
            message.strip(),
            flags=re.IGNORECASE,
        ):
            return None, None

    if response.status_code == 200:
        raise AccountError(
            "Forgejo API 未返回有效的登录身份。请检查实例地址和 API 配置。"
        )
    raise AccountError(
        f"Forgejo API 拒绝身份核验（HTTP {response.status_code}）。请检查实例和当前授权。"
    )


class Accounts:
    """OpenAI: Manage token-free profile metadata and credentials isolated in the local vault."""

    def __init__(self, data_dir: Path | None = None, vault: Vault | None = None):
        """OpenAI: Use a per-user store, with injectable paths and vaults for isolated verification."""
        self.root = data_dir if data_dir is not None else data_directory()
        self.path = self.root / "accounts.json"
        self.lock_path = self.root / "accounts.lock"
        self.vault = vault

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """OpenAI: Serialize profile and vault changes between the CLI and all MCP processes."""
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with FileLock(self.lock_path, timeout=30):
                yield
        except Timeout:
            raise AccountError("账号存储正在被另一个进程更新，请稍后重试。") from None
        except OSError:
            raise AccountError("无法读取或更新本机账号配置。") from None

    def _load(self) -> State:
        """OpenAI: Read and validate the local manifest while holding the account lock."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if (
                data["version"] != 1
                or not isinstance(data["profiles"], list)
                or not isinstance(data["retired"], list)
            ):
                raise ValueError

            profiles = {}
            keys = set()
            for record in data["profiles"]:
                profile = Profile(**record)
                validate_alias(profile.alias)
                if (
                    profile.alias in profiles
                    or profile.key in keys
                    or not _key_valid(profile.key)
                    or normalize_instance(profile.instance) != profile.instance
                    or profile.method not in ("oauth", "pat")
                    or (
                        profile.method == "oauth"
                        and not isinstance(profile.client_id, str)
                    )
                    or (profile.method == "pat" and profile.client_id is not None)
                    or (
                        profile.user_id is not None
                        and (type(profile.user_id) is not int or profile.user_id <= 0)
                    )
                    or (
                        profile.username is not None
                        and not isinstance(profile.username, str)
                    )
                    or ((profile.user_id is None) != (profile.username is None))
                ):
                    raise ValueError
                profiles[profile.alias] = profile
                keys.add(profile.key)

            active = data["active"]
            retired = set(data["retired"])
            if (active is not None and active not in profiles) or keys.intersection(
                retired
            ):
                raise ValueError
            if not all(_key_valid(key) for key in retired):
                raise ValueError
            return State(active, profiles, retired)
        except FileNotFoundError:
            return State()
        except (ValueError, TypeError, KeyError, AttributeError, AccountError):
            raise AccountError("本机账号配置格式无效，凭据未被读取。") from None

    def _save(self, state: State) -> None:
        """OpenAI: Transfer a complete manifest into place atomically without writing secrets."""
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.root, delete=False
        ) as output:
            temp = Path(output.name)
            try:
                json.dump(
                    {
                        "version": 1,
                        "active": state.active,
                        "profiles": [
                            asdict(profile) for profile in state.profiles.values()
                        ],
                        "retired": sorted(state.retired),
                    },
                    output,
                    ensure_ascii=False,
                    indent=2,
                )
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
                # OpenAI: A Windows file can only be replaced once its temporary write handle closes.
                output.close()
                temp.replace(self.path)
            finally:
                output.close()
                temp.unlink(missing_ok=True)

    def _vault(self) -> Vault:
        """OpenAI: Lazily open the native vault only for operations that need secret material."""
        if self.vault is None:
            self.vault = _native_vault()
        return self.vault

    def _grant_get(self, profile: Profile) -> oauth.TokenGrant:
        """OpenAI: Read the selected grant, requiring the vault record to match account metadata."""
        vault = self._vault()
        try:
            content = vault.get_password(APP_NAME, profile.key)
        except AccountError:
            raise
        except Exception:  # noqa: BLE001 - vault backends expose different platform errors
            raise AccountError(
                "无法读取本机凭据库，请确认它在当前用户会话下已解锁。"
            ) from None
        if content is None:
            raise AccountError("当前连接的本机凭据缺失，请重新登录。")

        try:
            record = json.loads(content)
            # OpenAI: Editing the local instance or account metadata cannot retarget stored credentials.
            if record["binding"] != self._binding(profile):
                raise ValueError
            grant = oauth.TokenGrant(**record["grant"])
            if (
                not oauth.is_token(grant.access_token)
                or (
                    grant.refresh_token is not None
                    and not oauth.is_token(grant.refresh_token)
                )
                or (
                    grant.expires_at is not None
                    and (
                        type(grant.expires_at) not in (int, float)
                        or not math.isfinite(grant.expires_at)
                    )
                )
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError, OverflowError):
            raise AccountError(
                "凭据与账号连接不匹配或格式无效，请通过本机终端重新登录。"
            ) from None
        return grant

    @staticmethod
    def _binding(profile: Profile) -> list:
        """OpenAI: Bind the vault record to the stable key, destination and verified account."""
        return [
            profile.key,
            profile.instance,
            profile.method,
            profile.client_id,
            profile.user_id,
        ]

    def _grant_put(self, profile: Profile, grant: oauth.TokenGrant) -> None:
        """OpenAI: Write the account-bound grant to the native vault."""
        vault = self._vault()
        try:
            vault.set_password(
                APP_NAME,
                profile.key,
                json.dumps({"binding": self._binding(profile), "grant": asdict(grant)}),
            )
        except AccountError:
            raise
        except Exception:  # noqa: BLE001 - keep credential values out of native error messages
            raise AccountError(
                "无法写入本机凭据库，请确认它在当前用户会话下已解锁。"
            ) from None

    def _cleanup(self, state: State) -> None:
        """OpenAI: Retry deletion of retired credentials after successful manifest updates."""
        remaining = set()
        for key in state.retired:
            try:
                vault = self._vault()
                if vault.get_password(APP_NAME, key) is not None:
                    vault.delete_password(APP_NAME, key)
            except Exception:  # noqa: BLE001 - a native vault failure is recoverable on the next cleanup
                remaining.add(key)
        if remaining != state.retired:
            state.retired = remaining
            try:
                self._save(state)
            except OSError:
                # OpenAI: A retry can safely recheck keys already removed from the vault.
                pass

    @staticmethod
    def _profile(state: State, alias: str | None) -> Profile:
        """OpenAI: Resolve one account exactly, without trying any other connection."""
        if alias is None:
            raise AccountError(
                "尚未选择 Forgejo 账号。请运行 accounts add 或 accounts use <别名>。"
            )
        profile = state.profiles.get(alias)
        if profile is None:
            raise AccountError("Forgejo 账号别名不存在。")
        return profile

    def status(self) -> dict:
        """OpenAI: Report the selected account without accessing the vault or the network."""
        with self._locked():
            state = self._load()
            active = (
                self._profile(state, state.active).public() if state.active else None
            )
            return {"active": active}

    def list(self) -> dict:
        """OpenAI: List account metadata and mark which alias is selected."""
        with self._locked():
            state = self._load()
            return {
                "active": state.active,
                "accounts": [profile.public() for profile in state.profiles.values()],
            }

    def select(self, alias: str) -> dict:
        """OpenAI: Select the account for future requests across host processes."""
        with self._locked():
            state = self._load()
            profile = self._profile(state, alias)
            if state.active != alias:
                state.active = alias
                self._save(state)
            return profile.public()

    def target(self, alias: str) -> Profile:
        """OpenAI: Snapshot the profile to which a manually renewed grant must remain bound."""
        with self._locked():
            return self._profile(self._load(), alias)

    def rename(self, alias: str, updated: str) -> dict:
        """OpenAI: Rename a profile and maintain its selection and credential binding."""
        validate_alias(updated)
        with self._locked():
            state = self._load()
            profile = self._profile(state, alias)
            if alias == updated:
                return profile.public()
            if updated in state.profiles:
                raise AccountError("新别名已被其他账号使用。")
            profile = replace(profile, alias=updated)
            del state.profiles[alias]
            state.profiles[updated] = profile
            if state.active == alias:
                state.active = updated
            self._save(state)
            return profile.public()

    def remove(self, alias: str, *, previous: Profile | None = None) -> dict:
        """OpenAI: Remove one account and retry deletion of any retired vault entries."""
        with self._locked():
            state = self._load()
            profile = self._profile(state, alias)
            if previous is not None and previous != profile:
                raise AccountError("该连接在等待确认时已变化，请重新核对账号后操作。")
            del state.profiles[alias]
            if state.active == alias:
                state.active = None
            state.retired.add(profile.key)
            self._save(state)
            self._cleanup(state)
            return {
                "removed": alias,
                "active": state.active,
                "credential_removed": profile.key not in state.retired,
            }

    def connect(
        self,
        instance: str,
        alias: str,
        method: str,
        grant: oauth.TokenGrant,
        *,
        client_id: str | None = None,
        previous: Profile | None = None,
    ) -> dict:
        """OpenAI: Validate then replace a single account's grant with revision and identity checks."""
        validate_alias(alias)
        instance = normalize_instance(instance)
        if method not in ("oauth", "pat") or (method == "oauth") != bool(client_id):
            raise AccountError("登录方式或 OAuth Client ID 不正确。")
        if not oauth.is_token(grant.access_token):
            raise AccountError("访问令牌为空或包含无效字符。")
        if previous is not None and (alias, instance, method) != (
            previous.alias,
            previous.instance,
            previous.method,
        ):
            raise AccountError("重新登录必须保留原连接的别名、实例及登录方式。")

        user_id, username = _identity(instance, method, grant.access_token)
        if (
            previous is not None
            and previous.user_id is not None
            and user_id != previous.user_id
        ):
            raise AccountError(
                "新授权的账号与原连接不一致，或无法核验是否同一账号。原连接保留，可为新授权使用独立别名。"
            )

        with self._locked():
            state = self._load()
            existing = state.profiles.get(alias)
            # OpenAI: Another process may have edited this profile while the browser was open.
            if existing != previous:
                raise AccountError("该别名已存在或连接已经变化，请核对账号列表后重试。")
            first = not state.profiles
            profile = Profile(
                alias, instance, method, uuid.uuid4().hex, client_id, user_id, username
            )
            # OpenAI: Stage the new key for cleanup if a crash occurs before the manifest commits.
            state.retired.add(profile.key)
            self._save(state)
            try:
                self._grant_put(profile, grant)
                state.profiles[alias] = profile
                if first:
                    state.active = alias
                if existing is not None:
                    state.retired.add(existing.key)
                state.retired.remove(profile.key)
                # OpenAI: Keep the old grant available until the new profile is durably selected.
                self._save(state)
            except (AccountError, OSError):
                self._cleanup(self._load())
                raise
            self._cleanup(state)
            result = profile.public()
            if existing is not None and existing.key in state.retired:
                result["old_credential_cleanup_pending"] = True
            return result

    def credentials(self, alias: str | None = None) -> Credentials:
        """OpenAI: Take a single account snapshot and refresh its OAuth grant when needed."""
        with self._locked():
            state = self._load()
            profile = self._profile(state, state.active if alias is None else alias)
            grant = self._grant_get(profile)
            if (
                profile.method == "oauth"
                and grant.expires_at is not None
                and grant.expires_at <= time.time() + 20
            ):
                if grant.refresh_token is None:
                    if grant.expires_at <= time.time():
                        raise AccountError("当前 OAuth 授权已过期，请重新登录。")
                else:
                    # OpenAI: Keep the lock through renewal as Forgejo may rotate single-use refresh tokens.
                    grant = oauth.refresh(
                        profile.instance, profile.client_id, grant.refresh_token
                    )
                    self._grant_put(profile, grant)
            return Credentials(
                profile.instance, profile.alias, profile.method, grant.access_token
            )
