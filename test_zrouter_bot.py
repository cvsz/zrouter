from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from zrouter_bot import Vault, VaultEntry
from zrouter_bot_storage import KeyringVaultBackend


class InMemoryKeyring:
    def __init__(self):
        self.values = {}

    def get(self, entry_id):
        return self.values.get(entry_id)

    def set(self, entry_id, value):
        self.values[entry_id] = value

    def delete(self, entry_id):
        self.values.pop(entry_id, None)


class TestVaultStorage(unittest.TestCase):
    def test_round_trip_keeps_secret_out_of_index(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            backend = InMemoryKeyring()
            vault = Vault(path, backend=backend)
            entry = VaultEntry(
                id="entry-1",
                name="test login",
                kind="login",
                value={"username": "tester", "password": "synthetic-test-secret"},
            )
            vault.add(entry)

            loaded = Vault(path, backend=backend)
            self.assertEqual(loaded.get("entry-1").value, entry.value)
            self.assertNotIn("synthetic-test-secret", path.read_text(encoding="utf-8"))
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)

    def test_legacy_plaintext_requires_explicit_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            entry = VaultEntry(
                id="legacy-1",
                name="legacy",
                kind="login",
                value={"password": "old-secret"},
            )
            path.write_text(json.dumps([entry.to_dict()]), encoding="utf-8")
            legacy_vault = Vault(path, backend=InMemoryKeyring())
            with self.assertRaisesRegex(RuntimeError, "legacy plaintext vault"):
                legacy_vault.list()
            with self.assertRaises(PermissionError):
                Vault.migrate_legacy(path, backend=InMemoryKeyring())

    def test_explicit_migration_moves_secrets_to_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            entry = VaultEntry(
                id="legacy-2",
                name="legacy",
                kind="login",
                value={"password": "old-secret"},
            )
            path.write_text(json.dumps([entry.to_dict()]), encoding="utf-8")
            backend = InMemoryKeyring()
            self.assertEqual(Vault.migrate_legacy(path, backend, confirm=True), 1)
            restored = Vault(path, backend=backend)
            self.assertEqual(restored.get("legacy-2").value, {"password": "old-secret"})
            self.assertNotIn("old-secret", path.read_text(encoding="utf-8"))

    def test_migration_rerun_does_not_overwrite_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            entry = VaultEntry("id", "synthetic", "login", {"password": "fixture"})
            path.write_text(json.dumps([entry.to_dict()]))
            store = InMemoryKeyring()
            self.assertEqual(Vault.migrate_legacy(path, store, confirm=True), 1)
            metadata = path.read_bytes()
            self.assertEqual(Vault.migrate_legacy(path, store, confirm=True), 0)
            self.assertEqual(path.read_bytes(), metadata)
            self.assertEqual(Vault(path, store).get("id").value, entry.value)

    def test_migration_rejects_duplicates_mixed_and_collision_without_changes(self):
        first = VaultEntry("id", "synthetic", "login", {"password": "fixture"})
        empty = VaultEntry("other", "metadata", "login", {})
        for entries, existing in (
            ([first, first], {}),
            ([first, empty], {}),
            ([first], {"id": '{"password":"existing"}'}),
            ([empty], {}),
        ):
            with (
                self.subTest(entries=len(entries), existing=bool(existing)),
                tempfile.TemporaryDirectory() as directory,
            ):
                path = Path(directory) / "vault.json"
                path.write_text(json.dumps([e.to_dict() for e in entries]))
                original = path.read_bytes()
                store = InMemoryKeyring()
                store.values.update(existing)
                with self.assertRaises(RuntimeError):
                    Vault.migrate_legacy(path, store, confirm=True)
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(store.values, existing)

    def test_migration_rollback_includes_partial_failed_write(self):
        class FailingStore(InMemoryKeyring):
            def set(self, entry_id, value):
                super().set(entry_id, value)
                if entry_id == "second":
                    raise RuntimeError("synthetic write failure")

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            entries = [
                VaultEntry(i, i, "secret", {"secret": i}) for i in ("first", "second")
            ]
            path.write_text(json.dumps([entry.to_dict() for entry in entries]))
            original = path.read_bytes()
            store = FailingStore()
            with self.assertRaises(RuntimeError):
                Vault.migrate_legacy(path, store, confirm=True)
            self.assertEqual(store.values, {})
            self.assertEqual(path.read_bytes(), original)

    def test_delete_failure_keeps_metadata_and_secret(self):
        class StuckStore(InMemoryKeyring):
            def delete(self, entry_id):
                pass

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            store = StuckStore()
            vault = Vault(path, store)
            vault.add(VaultEntry("id", "synthetic", "secret", {"secret": "fixture"}))
            original = path.read_bytes()
            with self.assertRaises(RuntimeError):
                vault.delete("id")
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(vault.get("id").value, {"secret": "fixture"})

    def test_native_delete_error_is_not_silent_for_existing_value(self):
        class DeleteError(Exception):
            pass

        class SupportedBackend:
            __module__ = "keyring.backends.SecretService"
            priority = 1

        fake_keyring = SimpleNamespace(
            get_keyring=lambda: SupportedBackend(),
            get_password=mock.Mock(return_value="synthetic-payload"),
            delete_password=mock.Mock(side_effect=DeleteError("synthetic failure")),
            errors=SimpleNamespace(PasswordDeleteError=DeleteError),
        )
        with (
            mock.patch.dict(sys.modules, {"keyring": fake_keyring}),
            self.assertRaises(RuntimeError),
        ):
            KeyringVaultBackend().delete("id")

    def test_insecure_keyring_backend_is_rejected(self):
        class InsecureBackend:
            __module__ = "keyrings.alt.file"
            priority = 1

        fake_keyring = SimpleNamespace(
            get_keyring=lambda: InsecureBackend(),
            errors=SimpleNamespace(PasswordDeleteError=Exception),
        )
        with (
            mock.patch.dict(sys.modules, {"keyring": fake_keyring}),
            self.assertRaisesRegex(
                RuntimeError, "Plaintext fallback is intentionally disabled"
            ),
        ):
            KeyringVaultBackend()

    def test_missing_keyring_secret_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            path.write_text(
                json.dumps(
                    [
                        {
                            "id": "missing-1",
                            "name": "missing",
                            "kind": "secret",
                            "value": {},
                            "created_at": 1.0,
                            "updated_at": 1.0,
                        }
                    ]
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "secret is missing"):
                Vault(path, backend=InMemoryKeyring()).get("missing-1")

    def test_invalid_keyring_payload_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            path.write_text(
                json.dumps(
                    [
                        {
                            "id": "bad-1",
                            "name": "bad",
                            "kind": "secret",
                            "value": {},
                            "created_at": 1.0,
                            "updated_at": 1.0,
                        }
                    ]
                ),
                encoding="utf-8",
            )
            backend = InMemoryKeyring()
            backend.set("bad-1", "[]")
            with self.assertRaisesRegex(TypeError, "must be a JSON object"):
                Vault(path, backend=backend).list()

    def test_corrupt_vault_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            path.write_text("{invalid", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                Vault(path, backend=InMemoryKeyring())

    def test_symlinked_vault_is_rejected(self):
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks are unavailable")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "target.json"
            target.write_text("[]", encoding="utf-8")
            link = root / "vault.json"
            try:
                link.symlink_to(target)
            except OSError as exc:
                self.skipTest(f"symlink creation is unavailable: {exc}")
            with self.assertRaises(RuntimeError):
                Vault(link, backend=InMemoryKeyring())


if __name__ == "__main__":
    unittest.main()
