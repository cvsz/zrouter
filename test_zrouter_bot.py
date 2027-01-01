from __future__ import annotations

import json
import multiprocessing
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


class FileFixtureKeyring:
    """Synthetic shared backend: never accesses the native keyring."""

    def __init__(self, path):
        self.path = Path(path)

    def get(self, entry_id):
        item = self.path / entry_id
        return item.read_text() if item.exists() else None

    def set(self, entry_id, value):
        (self.path / entry_id).write_text(value)

    def delete(self, entry_id):
        (self.path / entry_id).unlink(missing_ok=True)


def _vault_process_add(path, store_path, entry_id, ready, start):
    vault = Vault(Path(path), FileFixtureKeyring(store_path))
    ready.put(entry_id)
    if not start.wait(10):
        raise RuntimeError("test start timeout")
    vault.add(VaultEntry(entry_id, entry_id, "test", {"value": entry_id}))


def _vault_process_migrate(path, store_path, ready, start, results):
    ready.put("ready")
    if not start.wait(10):
        raise RuntimeError("test start timeout")
    results.put(
        Vault.migrate_legacy(Path(path), FileFixtureKeyring(store_path), confirm=True)
    )


def _vault_process_crash_migration(path, store_path):
    class CrashStore(FileFixtureKeyring):
        def set(self, entry_id, value):
            super().set(entry_id, value)
            os._exit(23)

    Vault.migrate_legacy(Path(path), CrashStore(store_path), confirm=True)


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

    def test_independent_process_writers_preserve_both_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            store_path = Path(directory) / "fixture-store"
            store_path.mkdir()
            context = multiprocessing.get_context("spawn")
            ready = context.Queue()
            start = context.Event()
            workers = [
                context.Process(
                    target=_vault_process_add,
                    args=(path, store_path, entry_id, ready, start),
                )
                for entry_id in ("one", "two")
            ]
            try:
                for worker in workers:
                    worker.start()
                self.assertEqual(
                    {ready.get(timeout=10), ready.get(timeout=10)}, {"one", "two"}
                )
                start.set()
                for worker in workers:
                    worker.join(15)
                    self.assertEqual(worker.exitcode, 0)
                vault = Vault(path, FileFixtureKeyring(store_path))
                self.assertEqual({e.id for e in vault.list()}, {"one", "two"})
            finally:
                start.set()
                for worker in workers:
                    if worker.is_alive():
                        worker.terminate()
                    worker.join(5)
                ready.close()

    def test_concurrent_migration_is_sequential_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            store_path = Path(directory) / "fixture-store"
            store_path.mkdir()
            entry = VaultEntry("one", "one", "test", {"value": "synthetic"})
            path.write_text(json.dumps([entry.to_dict()]))
            context = multiprocessing.get_context("spawn")
            ready = context.Queue()
            results = context.Queue()
            start = context.Event()
            workers = [
                context.Process(
                    target=_vault_process_migrate,
                    args=(path, store_path, ready, start, results),
                )
                for _ in range(2)
            ]
            try:
                for worker in workers:
                    worker.start()
                for _ in workers:
                    self.assertEqual(ready.get(timeout=10), "ready")
                start.set()
                for worker in workers:
                    worker.join(15)
                    self.assertEqual(worker.exitcode, 0)
                self.assertEqual(
                    sorted(results.get(timeout=5) for _ in workers), [0, 1]
                )
                self.assertEqual(
                    Vault(path, FileFixtureKeyring(store_path)).get("one").value,
                    entry.value,
                )
            finally:
                start.set()
                for worker in workers:
                    if worker.is_alive():
                        worker.terminate()
                    worker.join(5)
                ready.close()
                results.close()

    def test_crashed_migration_releases_lock_and_preserves_legacy_for_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            store_path = Path(directory) / "fixture-store"
            store_path.mkdir()
            entry = VaultEntry("one", "one", "test", {"value": "synthetic"})
            path.write_text(json.dumps([entry.to_dict()]))
            original = path.read_bytes()
            worker = multiprocessing.get_context("spawn").Process(
                target=_vault_process_crash_migration,
                args=(path, store_path),
            )
            worker.start()
            try:
                worker.join(15)
                self.assertEqual(worker.exitcode, 23)
            finally:
                if worker.is_alive():
                    worker.terminate()
                worker.join(5)
            store = FileFixtureKeyring(store_path)
            saved = store.get("one")
            self.assertIsNotNone(saved)
            with self.assertRaisesRegex(RuntimeError, "would overwrite"):
                Vault.migrate_legacy(path, store, confirm=True)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(store.get("one"), saved)

    @unittest.skipUnless(os.name == "posix", "POSIX symlink and mode test")
    def test_lock_refuses_symlink_and_uses_private_mode(self):
        import zrouter_bot_storage

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lock = root / ".vault-keyring.lock"
            target = root / "unrelated"
            target.write_text("unchanged")
            lock.symlink_to(target)
            with mock.patch.object(zrouter_bot_storage, "BOT_HOME", root):
                with self.assertRaisesRegex(RuntimeError, "symlinked vault lock"):
                    Vault(root / "vault.json", InMemoryKeyring())
                self.assertEqual(target.read_text(), "unchanged")
                lock.unlink()
                Vault(root / "vault.json", InMemoryKeyring())
                self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)

    def test_instances_reload_latest_index_before_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            store = InMemoryKeyring()
            first = Vault(path, store)
            second = Vault(path, store)
            first.add(VaultEntry("one", "one", "test", {"value": "a"}))
            second.add(VaultEntry("two", "two", "test", {"value": "b"}))
            self.assertEqual({e.id for e in first.list()}, {"one", "two"})
            self.assertEqual({e.id for e in Vault(path, store).list()}, {"one", "two"})
            second.delete("one")
            self.assertIsNone(first.get("one"))
            self.assertEqual(first.get("two").value, {"value": "b"})

    def test_instances_recheck_legacy_before_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            store = InMemoryKeyring()
            vault = Vault(path, store)
            entry = VaultEntry("legacy", "legacy", "test", {"value": "synthetic"})
            path.write_text(json.dumps([entry.to_dict()]))
            original = path.read_bytes()
            with self.assertRaisesRegex(RuntimeError, "legacy plaintext vault"):
                vault.add(VaultEntry("other", "other", "test", {"value": "x"}))
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(store.values, {})
            self.assertEqual(Vault.migrate_legacy(path, store, confirm=True), 1)
            self.assertEqual(vault.get("legacy").value, entry.value)

    def test_shared_backend_rejects_id_owned_by_another_index(self):
        with tempfile.TemporaryDirectory() as directory:
            store = InMemoryKeyring()
            first = Vault(Path(directory) / "a.json", store)
            second = Vault(Path(directory) / "b.json", store)
            first.add(VaultEntry("same", "one", "test", {"value": "a"}))
            before = dict(store.values)
            with self.assertRaises(RuntimeError):
                second.add(VaultEntry("same", "two", "test", {"value": "b"}))
            self.assertEqual(store.values, before)
            self.assertIsNone(second.get("same"))

    def test_backend_partial_write_failure_preserves_existing_value(self):
        class PartialWriteStore(InMemoryKeyring):
            fail_next = False

            def set(self, entry_id, value):
                super().set(entry_id, value)
                if self.fail_next:
                    self.fail_next = False
                    raise RuntimeError("fixture partial write")

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            store = PartialWriteStore()
            vault = Vault(path, store)
            entry = VaultEntry("one", "first", "test", {"value": "a"})
            vault.add(entry)
            before = path.read_bytes()
            store.fail_next = True
            with self.assertRaisesRegex(RuntimeError, "fixture partial write"):
                vault.add(VaultEntry("two", "second", "test", {"value": "b"}))
            self.assertIsNone(store.get("two"))
            self.assertEqual(path.read_bytes(), before)
            store.fail_next = True
            with self.assertRaisesRegex(RuntimeError, "fixture partial write"):
                vault.update("one", {"value": "new"})
            self.assertEqual(vault.get("one").value, entry.value)
            self.assertEqual(path.read_bytes(), before)

    def test_backend_silent_write_failure_does_not_commit_index(self):
        class SilentStore(InMemoryKeyring):
            def set(self, entry_id, value):
                pass

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            store = SilentStore()
            vault = Vault(path, store)
            with self.assertRaisesRegex(RuntimeError, "write could not be verified"):
                vault.add(VaultEntry("one", "first", "test", {"value": "a"}))
            self.assertFalse(path.exists())
            self.assertIsNone(store.get("one"))

    def test_two_instances_preserve_index_after_save_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            store = InMemoryKeyring()
            first = Vault(path, store)
            second = Vault(path, store)
            first.add(VaultEntry("one", "first", "test", {"value": "a"}))
            before = path.read_bytes()
            with (
                mock.patch.object(
                    second, "_save_index", side_effect=OSError("fixture")
                ),
                self.assertRaises(OSError),
            ):
                second.add(VaultEntry("two", "second", "test", {"value": "b"}))
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual({e.id for e in second.list()}, {"one"})
            self.assertIsNone(store.get("two"))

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

    def test_delete_index_failure_preserves_unfamiliar_value(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            store = InMemoryKeyring()
            vault = Vault(path, store)
            vault.add(VaultEntry("one", "first", "test", {"value": "original"}))
            before = path.read_bytes()
            external = json.dumps({"value": "synthetic-external"})

            def fail_index():
                store.set("one", external)
                raise OSError("fixture index failure")

            with (
                mock.patch.object(vault, "_save_index", side_effect=fail_index),
                self.assertRaisesRegex(RuntimeError, "rollback incomplete"),
            ):
                vault.delete("one")
            self.assertEqual(store.get("one"), external)
            self.assertEqual(path.read_bytes(), before)

    def test_delete_backend_failure_preserves_unfamiliar_value(self):
        external = json.dumps({"value": "synthetic-external"})

        class ExternalWriteStore(InMemoryKeyring):
            def delete(self, entry_id):
                super().delete(entry_id)
                self.set(entry_id, external)
                raise RuntimeError("fixture delete failure")

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vault.json"
            store = ExternalWriteStore()
            vault = Vault(path, store)
            vault.add(VaultEntry("one", "first", "test", {"value": "original"}))
            before = path.read_bytes()
            with self.assertRaisesRegex(RuntimeError, "rollback incomplete"):
                vault.delete("one")
            self.assertEqual(store.get("one"), external)
            self.assertEqual(path.read_bytes(), before)

    def test_delete_restoration_must_be_verified(self):
        class RestoreFailureStore(InMemoryKeyring):
            refuse_restore = False
            delete_error = False

            def set(self, entry_id, value):
                if not self.refuse_restore:
                    super().set(entry_id, value)

            def delete(self, entry_id):
                super().delete(entry_id)
                self.refuse_restore = True
                if self.delete_error:
                    raise RuntimeError("fixture delete failure")

        for delete_error in (True, False):
            with (
                self.subTest(delete_error=delete_error),
                tempfile.TemporaryDirectory() as directory,
            ):
                path = Path(directory) / "vault.json"
                store = RestoreFailureStore()
                store.delete_error = delete_error
                vault = Vault(path, store)
                vault.add(VaultEntry("one", "first", "test", {"value": "original"}))
                before = path.read_bytes()
                with (
                    mock.patch.object(
                        vault,
                        "_save_index",
                        side_effect=OSError("fixture index failure"),
                    ),
                    self.assertRaisesRegex(RuntimeError, "rollback incomplete"),
                ):
                    vault.delete("one")
                self.assertIsNone(store.get("one"))
                self.assertEqual(path.read_bytes(), before)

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
