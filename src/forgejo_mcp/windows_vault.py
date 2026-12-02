"""Windows Credential Manager adapter for account-bound binary grants."""

import ctypes
from ctypes import wintypes

from keyring.backends.Windows import WinVaultKeyring
from win32ctypes.pywin32 import pywintypes, win32cred

from .oauth import AccountError

_MAX_BLOB_BYTES = 2560
_ERROR_NOT_FOUND = 1168


class _NativeCredential(ctypes.Structure):
    """OpenAI: Provide the exact CREDENTIALW layout to the Windows credential API."""

    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


_cred_write = ctypes.WinDLL("Advapi32.dll", use_last_error=True).CredWriteW
_cred_write.argtypes = (ctypes.POINTER(_NativeCredential), wintypes.DWORD)
_cred_write.restype = wintypes.BOOL


def _target(service: str, key: str) -> str:
    """OpenAI: Give each grant its own native key even across separate account stores."""
    return f"{service}:{key}"


class WindowsVault:
    """OpenAI: Store UTF-8 grants on Windows and read older keyring-backed entries."""

    def __init__(self):
        """OpenAI: Prepare the compatibility reader for entries created by early versions."""
        self._legacy = WinVaultKeyring()

    def get_password(self, service: str, key: str) -> str | None:
        """OpenAI: Read the grant for one target, with compatibility for the previous layout."""
        try:
            record = win32cred.CredRead(
                _target(service, key), win32cred.CRED_TYPE_GENERIC
            )
        except pywintypes.error as error:
            if error.winerror != _ERROR_NOT_FOUND:
                raise
            return self._legacy.get_password(service, key)
        if record["UserName"] != key:
            raise AccountError("Windows 凭据条目与当前账号连接不匹配。")
        return record["CredentialBlob"].decode("utf-8")

    def set_password(self, service: str, key: str, value: str) -> None:
        """OpenAI: Store the grant in a single native write at its unique target."""
        # OpenAI: keyring's UTF-16 representation exceeds WinCred's 2560-byte limit
        # for ordinary pairs of Forgejo RS256 access and refresh token strings.
        encoded = value.encode("utf-8")
        if len(encoded) > _MAX_BLOB_BYTES:
            raise AccountError("此授权超过 Windows 凭据管理器的单条凭据容量。")
        blob = (ctypes.c_ubyte * len(encoded)).from_buffer_copy(encoded)
        credential = _NativeCredential(
            Type=win32cred.CRED_TYPE_GENERIC,
            TargetName=_target(service, key),
            Comment="LLK Forgejo MCP",
            CredentialBlobSize=len(blob),
            CredentialBlob=blob,
            Persist=win32cred.CRED_PERSIST_LOCAL_MACHINE,
            UserName=key,
        )
        if not _cred_write(ctypes.byref(credential), 0):
            raise ctypes.WinError(ctypes.get_last_error())

    def delete_password(self, service: str, key: str) -> None:
        """OpenAI: Remove the grant from either supported native target layout."""
        try:
            win32cred.CredDelete(_target(service, key), win32cred.CRED_TYPE_GENERIC)
        except pywintypes.error as error:
            if error.winerror != _ERROR_NOT_FOUND:
                raise
        if self._legacy.get_password(service, key) is not None:
            self._legacy.delete_password(service, key)
