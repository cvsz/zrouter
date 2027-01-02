"""Bot persistence primitives with OS-backed credential storage."""

from __future__ import annotations

import json
import logging
import os
import stat
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

from zrouter_bot_models import VaultEntry

log = logging.getLogger("zrouter-bot")

HOME = Path.home()
BOT_HOME = HOME / ".zrouter_bot"
BOT_HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
if os.name == "posix":
    os.chmod(BOT_HOME, 0o700)

VAULT_FILE = BOT_HOME / "vault.json"
MEMORY_FILE = BOT_HOME / "memory.json"
KEYRING_SERVICE = "zrouter.bot.vault.v1"


# All Vault instances sharing this account's native keyring service must use
# this same persistent lock; a per-index lock would not prevent collisions
# between different vault indexes. Do not unlink the lock file.
_VAULT_THREAD_LOCK = threading.Lock()


@contextmanager
def _vault_service_lock() -> Iterator[None]:
    """Serialize cooperative local callers with the same private BOT_HOME."""
    with _VAULT_THREAD_LOCK:
        lock_path = BOT_HOME / ".vault-keyring.lock"
        if lock_path.is_symlink():
            raise RuntimeError("refusing symlinked vault lock")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(lock_path, flags, 0o600)
        locked = False
        try:
            opened = os.fstat(fd)
            actual = lock_path.lstat()
            if (
                not stat.S_ISREG(opened.st_mode)
                or not stat.S_ISREG(actual.st_mode)
                or not os.path.samestat(opened, actual)
                or getattr(actual, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
            ):
                raise RuntimeError("refusing unsafe vault lock")
            if os.name == "posix":
                if opened.st_uid != os.getuid() or opened.st_nlink != 1:
                    raise RuntimeError("refusing shared or unowned vault lock")
                os.fchmod(fd, 0o600)
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX)
            elif os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                # Windows byte-range locks may extend beyond EOF.
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            else:
                raise RuntimeError("unsupported OS for secure vault locking")
            locked = True
            yield
        finally:
            try:
                if locked and os.name == "posix":
                    fcntl.flock(fd, fcntl.LOCK_UN)
                elif locked and os.name == "nt":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            finally:
                os.close(fd)


class VaultBackend(Protocol):
    """Secret backend contract. Implementations must protect values at rest."""

    def get(self, entry_id: str) -> str | None: ...
    def set(self, entry_id: str, value: str) -> None: ...
    def delete(self, entry_id: str) -> None: ...


class KeyringVaultBackend:
    """Adapter for supported native OS credential stores.

    Insecure backends are rejected.
    """

    _ALLOWED_BACKENDS = (
        "keyring.backends.SecretService",
        "keyring.backends.macOS",
        "keyring.backends.Windows",
    )

    def __init__(self) -> None:
        try:
            import keyring
        except ImportError as exc:
            raise RuntimeError(
                "secure vault requires the 'keyring' package; install zrouter[secure-vault]"
            ) from exc
        backend = keyring.get_keyring()
        module = type(backend).__module__
        priority = getattr(backend, "priority", 0)
        if priority <= 0 or not any(
            module.startswith(name) for name in self._ALLOWED_BACKENDS
        ):
            raise RuntimeError(
                "no supported native OS credential store is available; "
                "configure SecretService, macOS Keychain, or Windows Credential Locker. "
                "Plaintext fallback is intentionally disabled."
            )
        self._keyring = keyring

    def get(self, entry_id: str) -> str | None:
        return self._keyring.get_password(KEYRING_SERVICE, entry_id)

    def set(self, entry_id: str, value: str) -> None:
        self._keyring.set_password(KEYRING_SERVICE, entry_id, value)

    def delete(self, entry_id: str) -> None:
        if self.get(entry_id) is None:
            return
        try:
            self._keyring.delete_password(KEYRING_SERVICE, entry_id)
        except self._keyring.errors.PasswordDeleteError:
            raise RuntimeError("native keyring deletion failed") from None
        if self.get(entry_id) is not None:
            raise RuntimeError("native keyring deletion could not be verified")


def _validate_entry_id(entry_id: str) -> str:
    if (
        not isinstance(entry_id, str)
        or not entry_id
        or len(entry_id) > 128
        or any(ord(char) < 32 for char in entry_id)
    ):
        raise ValueError("vault entry id must be 1-128 printable characters")
    return entry_id


def _decode_secret(value: str) -> dict[str, Any]:
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("vault secret payload is invalid JSON") from exc
    if not isinstance(decoded, dict):
        raise TypeError("vault secret payload must be a JSON object")
    return decoded


def _encode_secret(value: dict[str, Any]) -> str:
    if not isinstance(value, dict):
        raise TypeError("vault secret value must be a JSON object")
    try:
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("vault secret value must be JSON-serializable") from exc


def _rollback_attempted_write(
    backend: VaultBackend, entry_id: str, previous: str | None, attempted: str | None
) -> None:
    """Compensate a cooperative writer failure without clobbering unknown data."""
    try:
        current = backend.get(entry_id)
        if current == previous:
            return
        if current != attempted:
            raise RuntimeError("vault secret changed unexpectedly")
        if previous is None:
            backend.delete(entry_id)
        else:
            backend.set(entry_id, previous)
        if backend.get(entry_id) != previous:
            raise RuntimeError("vault secret rollback could not be verified")
    except Exception:  # noqa: BLE001 - avoid exposing backend diagnostics
        raise RuntimeError(
            "vault secret rollback incomplete; recovery required"
        ) from None


class Vault:
    """Credential metadata on disk; values live only in the native OS keyring."""

    def __init__(
        self, path: Path = VAULT_FILE, backend: VaultBackend | None = None
    ) -> None:
        self.path = Path(path)
        self._backend = backend
        self._entries: dict[str, VaultEntry] = {}
        self._legacy_detected = False
        with _vault_service_lock():
            self._load()

    def _get_backend(self) -> VaultBackend:
        if self._backend is None:
            self._backend = KeyringVaultBackend()
        return self._backend

    def _load(self) -> None:
        if self.path.is_symlink():
            raise RuntimeError("refusing to read a symlinked vault index")
        if not self.path.exists():
            self._entries = {}
            self._legacy_detected = False
            return
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(self.path, flags)
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            try:
                with os.fdopen(fd, "r", encoding="utf-8") as stream:
                    data = json.load(stream)
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
            if not isinstance(data, list):
                raise TypeError("vault index root must be a JSON array")
            entries: dict[str, VaultEntry] = {}
            for raw in data:
                if not isinstance(raw, dict):
                    raise TypeError("vault index entries must be objects")
                value = raw.get("value", {})
                if value:
                    self._legacy_detected = True
                    self._entries = {}
                    return
                metadata = {**raw, "value": {}}
                entry = VaultEntry.from_dict(metadata)
                _validate_entry_id(entry.id)
                if entry.id in entries:
                    raise ValueError("duplicate vault entry id")
                entries[entry.id] = entry
            self._entries = entries
            self._legacy_detected = False
        except RuntimeError:
            raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.exception("Vault index could not be loaded; refusing to overwrite it")
            raise RuntimeError(
                "vault index is unreadable or corrupt; refusing to start with an empty vault"
            ) from exc

    def _save_index(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            os.chmod(self.path.parent, 0o700)
        tmp = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            payload = [
                {
                    "id": entry.id,
                    "name": entry.name,
                    "kind": entry.kind,
                    "value": {},
                    "created_at": entry.created_at,
                    "updated_at": entry.updated_at,
                }
                for entry in self._entries.values()
            ]
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass
            raise

    def _ensure_not_legacy(self) -> None:
        if self._legacy_detected:
            raise RuntimeError(
                "legacy plaintext vault detected; use the explicit "
                "Vault.migrate_legacy(..., confirm=True) migration"
            )

    def list(self) -> list[VaultEntry]:
        with _vault_service_lock():
            self._load()
            self._ensure_not_legacy()
            backend = self._get_backend() if self._entries else self._backend
            result: list[VaultEntry] = []
            for entry in self._entries.values():
                value = backend.get(entry.id) if backend is not None else None
                if value is None:
                    raise RuntimeError(
                        f"vault secret is missing for entry {entry.id!r}"
                    )
                result.append(
                    VaultEntry.from_dict(
                        {**entry.to_dict(), "value": _decode_secret(value)}
                    )
                )
            return result

    def get(self, entry_id: str) -> VaultEntry | None:
        entry_id = _validate_entry_id(entry_id)
        with _vault_service_lock():
            self._load()
            self._ensure_not_legacy()
            entry = self._entries.get(entry_id)
            if entry is None:
                return None
            value = self._get_backend().get(entry_id)
            if value is None:
                raise RuntimeError(f"vault secret is missing for entry {entry_id!r}")
            return VaultEntry.from_dict(
                {**entry.to_dict(), "value": _decode_secret(value)}
            )

    def add(self, entry: VaultEntry) -> VaultEntry:
        _validate_entry_id(entry.id)
        encoded = _encode_secret(entry.value)
        with _vault_service_lock():
            self._load()
            self._ensure_not_legacy()
            backend = self._get_backend()
            previous = backend.get(entry.id)
            old_entry = self._entries.get(entry.id)
            if old_entry is None and previous is not None:
                raise RuntimeError("vault entry id already exists in shared keyring")
            if old_entry is not None and previous is None:
                raise RuntimeError("vault secret is missing for existing entry")
            metadata = VaultEntry.from_dict({**entry.to_dict(), "value": {}})
            try:
                backend.set(entry.id, encoded)
                if backend.get(entry.id) != encoded:
                    raise RuntimeError("vault secret write could not be verified")
                self._entries[entry.id] = metadata
                self._save_index()
            except Exception:
                self._entries.pop(entry.id, None)
                if old_entry is not None:
                    self._entries[entry.id] = old_entry
                _rollback_attempted_write(backend, entry.id, previous, encoded)
                raise
            return entry

    def update(self, entry_id: str, value: dict[str, Any]) -> VaultEntry | None:
        entry_id = _validate_entry_id(entry_id)
        with _vault_service_lock():
            self._load()
            self._ensure_not_legacy()
            entry = self._entries.get(entry_id)
            if entry is None:
                return None
            backend = self._get_backend()
            previous = backend.get(entry_id)
            if previous is None:
                raise RuntimeError(f"vault secret is missing for entry {entry_id!r}")
            encoded = _encode_secret(value)
            updated = VaultEntry.from_dict(
                {**entry.to_dict(), "value": {}, "updated_at": time.time()}
            )
            try:
                backend.set(entry_id, encoded)
                if backend.get(entry_id) != encoded:
                    raise RuntimeError("vault secret write could not be verified")
                self._entries[entry_id] = updated
                self._save_index()
            except Exception:
                self._entries[entry_id] = entry
                _rollback_attempted_write(backend, entry_id, previous, encoded)
                raise
            return VaultEntry.from_dict({**updated.to_dict(), "value": value})

    def delete(self, entry_id: str) -> bool:
        entry_id = _validate_entry_id(entry_id)
        with _vault_service_lock():
            self._load()
            self._ensure_not_legacy()
            entry = self._entries.get(entry_id)
            if entry is None:
                return False
            backend = self._get_backend()
            previous = backend.get(entry_id)
            if previous is None:
                raise RuntimeError(f"vault secret is missing for entry {entry_id!r}")
            try:
                backend.delete(entry_id)
                if backend.get(entry_id) is not None:
                    raise RuntimeError("vault secret deletion could not be verified")
            except Exception:
                _rollback_attempted_write(backend, entry_id, previous, None)
                raise
            del self._entries[entry_id]
            try:
                self._save_index()
            except Exception:
                self._entries[entry_id] = entry
                _rollback_attempted_write(backend, entry_id, previous, None)
                raise
            return True

    @classmethod
    def migrate_legacy(
        cls,
        path: Path = VAULT_FILE,
        backend: VaultBackend | None = None,
        *,
        confirm: bool = False,
    ) -> int:
        """Move a legacy plaintext JSON vault into the OS keyring after explicit confirmation."""
        if not confirm:
            raise PermissionError("legacy vault migration requires confirm=True")
        with _vault_service_lock():
            return cls._migrate_legacy_locked(Path(path), backend)

    @classmethod
    def _migrate_legacy_locked(cls, path: Path, backend: VaultBackend | None) -> int:
        if path.is_symlink():
            raise RuntimeError("refusing to migrate a symlinked legacy vault")
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(path, flags)
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "r", encoding="utf-8") as stream:
                raw_entries = json.load(stream)
            if not isinstance(raw_entries, list):
                raise TypeError("legacy vault root must be a JSON array")
            if not all(isinstance(item, dict) for item in raw_entries):
                raise TypeError("legacy vault entries must be objects")
            entries = [VaultEntry.from_dict(item) for item in raw_entries]
            seen: set[str] = set()
            for entry in entries:
                _validate_entry_id(entry.id)
                if entry.id in seen:
                    raise ValueError("duplicate vault entry id")
                seen.add(entry.id)
                _encode_secret(entry.value)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise RuntimeError("legacy vault is unreadable or invalid") from exc
        if not entries:
            return 0
        store = backend or KeyringVaultBackend()
        if not any(entry.value for entry in entries):
            # Metadata-only indexes are already migrated only when all secrets
            # exist and decode correctly. Do not rewrite addressable credentials.
            for entry in entries:
                existing = store.get(entry.id)
                if existing is None:
                    raise RuntimeError("ambiguous metadata-only vault entry")
                _decode_secret(existing)
            return 0
        if any(not entry.value for entry in entries):
            raise RuntimeError("ambiguous mixed plaintext and metadata vault")
        if any(store.get(entry.id) is not None for entry in entries):
            raise RuntimeError(
                "vault migration would overwrite an existing keyring entry"
            )
        written: dict[str, str] = {}
        try:
            for entry in entries:
                if store.get(entry.id) is not None:
                    raise RuntimeError(
                        "vault migration encountered an existing keyring entry"
                    )
                encoded = _encode_secret(entry.value)
                # Record the attempted write before calling a backend that could
                # write successfully and then raise. Never delete unrelated values.
                written[entry.id] = encoded
                store.set(entry.id, encoded)
                if store.get(entry.id) != encoded:
                    raise RuntimeError("vault migration write could not be verified")
            metadata = object.__new__(cls)
            metadata.path = path
            metadata._backend = store
            metadata._entries = {
                entry.id: VaultEntry.from_dict({**entry.to_dict(), "value": {}})
                for entry in entries
            }
            metadata._save_index()
        except Exception:
            rollback_failed = False
            for entry_id, encoded in reversed(written.items()):
                try:
                    if store.get(entry_id) == encoded:
                        store.delete(entry_id)
                        if store.get(entry_id) is not None:
                            raise RuntimeError("keyring rollback deletion not verified")
                except Exception:  # noqa: BLE001 - try all rollback entries
                    # Backend exception messages or IDs may include sensitive data.
                    rollback_failed = True
                    log.error("failed to roll back a keyring migration entry")
            if rollback_failed:
                raise RuntimeError("vault migration rollback incomplete") from None
            raise
        return len(entries)


# --------------------------------------------------------------------------- #
# Memory — per-bot context persistence
# --------------------------------------------------------------------------- #
class Memory:
    """Simple key/value memory store persisted to disk."""

    def __init__(self, path: Path = MEMORY_FILE) -> None:
        self.path = path
        self._mem: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            self._mem = {}
            return
        try:
            with self.path.open("r", encoding="utf-8") as f:
                self._mem = json.load(f)
        except (OSError, ValueError):
            log.exception("Failed to load memory; starting empty")
            self._mem = {}

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(self._mem, f, indent=2)
        os.replace(tmp, self.path)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._mem.get(key, default)

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._mem[key] = value
            self._save()

    def delete(self, key: str) -> bool:
        with self._lock:
            if key not in self._mem:
                return False
            del self._mem[key]
            self._save()
            return True

    def all(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._mem)
