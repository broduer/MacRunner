"""Tests for safe data-folder cleanup."""

from __future__ import annotations

import io
import os
import tempfile
import time
import unittest
from pathlib import Path

from macrunner.storage import StorageManager, StorageError
from macrunner.uploads import UploadStore
from macrunner.util import AppError, OperationGate


OLD = time.time() - 48 * 3600


def _write(path: Path, data: bytes, *, age_hours: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if age_hours is not None:
        stamp = time.time() - age_hours * 3600
        os.utime(path, (stamp, stamp))
    return path


def _age_tree(root: Path, hours: float) -> None:
    stamp = time.time() - hours * 3600
    paths = [root]
    if root.is_dir():
        for current, dirs, files in os.walk(root):
            base = Path(current)
            paths.extend(base / name for name in dirs)
            paths.extend(base / name for name in files)
    for path in paths:
        try:
            if path.is_symlink():
                continue
            os.utime(path, (stamp, stamp))
        except OSError:
            pass


class StorageManagerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "MacRunner"
        self.root.mkdir()
        self._build_tree(self.root)
        self.manager = StorageManager(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def _build_tree(root: Path) -> None:
        # Safe-to-remove cache and staging files.
        _write(root / "tools" / "cache" / "qemu-setup.exe", b"q" * 1000)
        _write(root / "tools" / "cache" / "OpenCore.zip", b"o" * 500)
        _write(root / "tools" / "7zip-extract" / "7z.exe", b"7" * 100)
        _write(root / "vm" / "OpenCore.new" / "config.plist", b"n" * 200)
        _write(root / "vm" / "OpenCore.img.new", b"i" * 300)
        _write(root / "vm" / "BaseSystem.img.new", b"b" * 50)
        _age_tree(root / "tmp" / "uploads" / "old-session", 48)
        _write(root / "tmp" / "uploads" / "old-session" / "files" / "App.dmg", b"u" * 800, age_hours=48)
        _age_tree(root / "tmp" / "uploads" / "old-session", 48)
        _write(root / "tmp" / "uploads" / "new-session" / "files" / "App.dmg", b"r" * 700)
        _write(root / "tmp" / "trash" / "old-trash" / "App.app" / "file", b"t" * 300)
        _age_tree(root / "tmp" / "trash" / "old-trash", 48)
        _write(root / "tmp" / "trash" / "new-trash" / "file", b"n" * 40)
        _write(root / "apps" / ".staging" / "old-stage" / "file", b"s" * 250)
        _age_tree(root / "apps" / ".staging" / "old-stage", 48)
        _write(root / "apps" / ".staging" / "new-stage" / "file", b"n" * 20)
        _write(root / "tmp" / "orphan.tmp", b"x" * 50, age_hours=48)
        _write(root / "tmp" / "recent.tmp", b"y" * 30)

        # Protected files and directories that must never be reported or removed.
        _write(root / "vm" / "macOS.qcow2", b"d" * 5000)
        _write(root / "vm" / "BaseSystem.img", b"m" * 4000)
        _write(root / "vm" / "OpenCore.img", b"e" * 400)
        _write(root / "vm" / "OpenCore" / "config.plist", b"c" * 60)
        _write(root / "vm" / "setup_state.json", b"{}" * 10, age_hours=48)
        _write(root / "vm" / "operation.lock", b"lock", age_hours=48)
        _write(root / "apps" / "abcdef012345" / "App.app" / "file", b"a" * 900, age_hours=48)
        _write(root / "backups" / "20260101-120000-abcdef" / "disk.qcow2", b"k" * 10000, age_hours=48)
        _write(root / "backups" / ".tmp-abc" / "disk.qcow2", b"k" * 300, age_hours=48)
        _write(root / "library.json", b"{}", age_hours=48)
        _write(root / "server_state.json", b"{}", age_hours=48)
        _write(root / "ssh" / "macrunner_ed25519", b"private", age_hours=48)
        _write(root / "tmp" / "vm_state.json", b"{}", age_hours=48)
        _write(root / "tmp" / "server_state.json", b"{}", age_hours=48)
        _write(root / "tmp" / "operation.lock", b"lock", age_hours=48)

    def items(self, snapshot):
        return {item["id"]: item for item in snapshot["items"]}

    def test_snapshot_sizes_and_protected_exclusions(self):
        snap = self.manager.snapshot()
        self.assertTrue(snap["ok"])
        items = self.items(snap)
        self.assertEqual(
            set(items),
            {
                "tools-cache",
                "tools-staging",
                "vm-staging",
                "stale-uploads",
                "library-staging",
                "tmp-trash",
                "stale-tmp",
            },
        )
        self.assertEqual(items["tools-cache"]["bytes"], 1500)
        self.assertEqual(items["tools-cache"]["file_count"], 2)
        self.assertEqual(items["tools-staging"]["bytes"], 100)
        self.assertEqual(items["vm-staging"]["bytes"], 550)
        self.assertEqual(items["stale-uploads"]["bytes"], 800)
        self.assertEqual(items["library-staging"]["bytes"], 250)
        self.assertEqual(items["tmp-trash"]["bytes"], 300)
        self.assertEqual(items["stale-tmp"]["bytes"], 50)
        self.assertEqual(snap["total_reclaimable_bytes"], 1500 + 100 + 550 + 800 + 250 + 300 + 50)
        all_paths = " ".join(item["path"] for item in snap["items"])
        self.assertNotIn("macOS.qcow2", all_paths)
        for item in snap["items"]:
            self.assertRegex(item["id"], r"^[a-z0-9-]+$")
            self.assertTrue(item["safe_to_remove"])
            self.assertFalse(item["active"])
            self.assertNotIn("_targets", item)

    def test_stale_uploads_follows_upload_ttl_setting(self):
        session_30h = self.root / "tmp" / "uploads" / "session-30h"
        _write(session_30h / "files" / "App.dmg", b"z" * 100, age_hours=30)
        _age_tree(session_30h, 30)

        default_item = self.items(self.manager.snapshot())["stale-uploads"]
        self.assertEqual(default_item["bytes"], 800 + 100)
        self.assertIn("older than 24 hours", default_item["description"])
        self.assertIn("older than 24 hours", default_item["reason"])

        longer = StorageManager(self.root, upload_max_age_hours=48)
        item = self.items(longer.snapshot())["stale-uploads"]
        self.assertEqual(item["bytes"], 800)
        self.assertIn("older than 48 hours", item["description"])
        self.assertIn("older than 48 hours", item["reason"])
        result = longer.clean(["stale-uploads"])
        self.assertEqual(result["failed"], [])
        self.assertFalse((self.root / "tmp" / "uploads" / "old-session").exists())
        self.assertTrue((session_30h / "files" / "App.dmg").is_file())
        self.assertTrue((self.root / "tmp" / "uploads" / "new-session" / "files" / "App.dmg").is_file())

        longest = StorageManager(self.root, upload_max_age_hours=72)
        self.assertNotIn("stale-uploads", self.items(longest.snapshot()))
        self.assertTrue((session_30h / "files" / "App.dmg").is_file())

    def test_snapshot_lists_active_uploads_when_store_is_attached(self):
        store = UploadStore(self.root)
        created = store.create("file", "Live.dmg")
        session_id = created["session_id"]
        store.write_chunk(session_id, None, 0, io.BytesIO(b"live"), 4, total=10)
        manager = StorageManager(self.root, uploads=store)
        snap = manager.snapshot()
        active = snap["active_uploads"]
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["session_id"], session_id)
        self.assertEqual(active[0]["filename"], "Live.dmg")
        self.assertEqual(active[0]["bytes"], 4)
        self.assertEqual(snap["active_uploads_bytes"], 4)

    def test_clean_reports_skipped_in_use_stale_uploads(self):
        store = UploadStore(self.root)
        created = store.create("file", "Busy.dmg")
        session_id = created["session_id"]
        store.write_chunk(session_id, None, 0, io.BytesIO(b"busy"), 4, total=10)
        session_dir = self.root / "tmp" / "uploads" / session_id
        store.claim_owner(session_id, "Busy.dmg")
        _age_tree(session_dir, 48)
        manager = StorageManager(self.root, uploads=store)

        result = manager.clean(["stale-uploads"])
        self.assertEqual(result["removed_ids"], ["stale-uploads"])
        self.assertEqual(result["skipped_in_use"], 1)
        self.assertEqual(result["skipped_in_use_names"], ["Busy.dmg"])
        self.assertFalse((self.root / "tmp" / "uploads" / "old-session").exists())
        self.assertTrue(session_dir.exists())

        store.release_owner(session_id)
        cleanup = manager.clean(["stale-uploads"])
        self.assertEqual(cleanup["skipped_in_use"], 0)
        self.assertFalse(session_dir.exists())

    def test_clean_reports_skipped_when_only_in_use_stale_upload_remains(self):
        store = UploadStore(self.root)
        created = store.create("file", "Busy.dmg")
        session_id = created["session_id"]
        store.write_chunk(session_id, None, 0, io.BytesIO(b"busy"), 4, total=10)
        session_dir = self.root / "tmp" / "uploads" / session_id
        store.claim_owner(session_id, "Busy.dmg")
        _age_tree(session_dir, 48)
        manager = StorageManager(self.root, uploads=store)

        first = manager.clean()
        self.assertEqual(first["skipped_in_use"], 1)
        self.assertEqual(first["skipped_in_use_names"], ["Busy.dmg"])
        self.assertNotIn("stale-uploads", self.items(first["snapshot"]))
        self.assertTrue(session_dir.exists())

        second = manager.clean()
        self.assertEqual(second["snapshot"]["items"], [])
        self.assertEqual(second["skipped_in_use"], 1)
        self.assertEqual(second["skipped_in_use_names"], ["Busy.dmg"])
        explicit = manager.clean(["tools-cache"])
        self.assertEqual(explicit["skipped_in_use"], 0)
        self.assertEqual(explicit["skipped_in_use_names"], [])

    def test_upload_ttl_out_of_range_values_are_clamped(self):
        low = StorageManager(self.root, upload_max_age_hours=-5)
        high = StorageManager(self.root, upload_max_age_hours=9999)
        self.assertEqual(low.upload_max_age_hours, 1.0)
        self.assertEqual(high.upload_max_age_hours, 720.0)

    def test_setup_marks_cache_and_staging_unsafe(self):
        snap = self.manager.snapshot(setup_active=True)
        items = self.items(snap)
        for item_id in ("tools-cache", "tools-staging", "vm-staging"):
            self.assertFalse(items[item_id]["safe_to_remove"])
            self.assertTrue(items[item_id]["active"])
            self.assertIn("setup", items[item_id]["reason"].lower())
        self.assertEqual(snap["total_reclaimable_bytes"], 800 + 250 + 300 + 50)
        result = self.manager.clean(setup_active=True)
        remaining = self.items(result["snapshot"])
        self.assertTrue(remaining["tools-cache"]["safe_to_remove"] is False)
        self.assertTrue((self.root / "tools" / "cache" / "qemu-setup.exe").is_file())
        self.assertTrue((self.root / "vm" / "OpenCore.img.new").is_file())
        self.assertNotIn("stale-uploads", remaining)

    def test_clean_selected_item_only(self):
        result = self.manager.clean(["tools-cache"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["removed_ids"], ["tools-cache"])
        self.assertEqual(result["removed_bytes"], 1500)
        self.assertEqual(result["removed_files"], 2)
        self.assertEqual(result["failed"], [])
        self.assertFalse((self.root / "tools" / "cache").exists() and any((self.root / "tools" / "cache").iterdir()))
        self.assertTrue((self.root / "tools" / "7zip-extract" / "7z.exe").is_file())
        self.assertTrue((self.root / "tmp" / "uploads" / "old-session" / "files" / "App.dmg").is_file())
        remaining = self.items(result["snapshot"])
        self.assertNotIn("tools-cache", remaining)
        self.assertIn("stale-uploads", remaining)

    def test_clean_all_keeps_protected_and_recent_files(self):
        result = self.manager.clean()
        self.assertTrue(result["ok"])
        self.assertEqual(
            set(result["removed_ids"]),
            {
                "tools-cache",
                "tools-staging",
                "vm-staging",
                "stale-uploads",
                "library-staging",
                "tmp-trash",
                "stale-tmp",
            },
        )
        self.assertEqual(result["failed"], [])
        self.assertEqual(result["removed_bytes"], 1500 + 100 + 550 + 800 + 250 + 300 + 50)
        self.assertEqual(result["snapshot"]["items"], [])

        # Protected and recent files are still present.
        for relative in (
            "vm/macOS.qcow2",
            "vm/BaseSystem.img",
            "vm/OpenCore.img",
            "vm/OpenCore/config.plist",
            "vm/setup_state.json",
            "vm/operation.lock",
            "apps/abcdef012345/App.app/file",
            "backups/20260101-120000-abcdef/disk.qcow2",
            "backups/.tmp-abc/disk.qcow2",
            "library.json",
            "server_state.json",
            "ssh/macrunner_ed25519",
            "tmp/vm_state.json",
            "tmp/server_state.json",
            "tmp/operation.lock",
            "tmp/uploads/new-session/files/App.dmg",
            "tmp/trash/new-trash/file",
            "apps/.staging/new-stage/file",
            "tmp/recent.tmp",
        ):
            self.assertTrue((self.root / relative).exists(), relative)
        self.assertFalse((self.root / "tmp" / "uploads" / "old-session").exists())
        self.assertFalse((self.root / "tmp" / "orphan.tmp").exists())
        self.assertFalse((self.root / "apps" / ".staging" / "old-stage").exists())
        self.assertFalse((self.root / "tmp" / "trash" / "old-trash").exists())

    def test_unknown_or_unsafe_ids_are_ignored(self):
        result = self.manager.clean(["does-not-exist", "../macOS.qcow2"])
        self.assertEqual(result["removed_ids"], [])
        self.assertEqual(result["removed_bytes"], 0)
        self.assertTrue((self.root / "vm" / "macOS.qcow2").is_file())
        with self.assertRaises(StorageError):
            self.manager.clean("tools-cache")  # type: ignore[arg-type]

    def test_gate_blocks_and_releases_cleanup(self):
        gate = OperationGate(self.root)
        self.assertTrue(gate.acquire("setup"))
        manager = StorageManager(self.root, gate)
        try:
            with self.assertRaises(AppError) as ctx:
                manager.clean()
            self.assertEqual(ctx.exception.code, "vm_busy")
            self.assertEqual(ctx.exception.status, 409)
            self.assertTrue((self.root / "tools" / "cache" / "qemu-setup.exe").is_file())
        finally:
            gate.release("setup")
        self.assertIsNone(gate.owner())
        result = manager.clean(["tools-cache"])
        self.assertEqual(result["removed_ids"], ["tools-cache"])
        self.assertIsNone(gate.owner())
        self.assertTrue(gate.acquire("backup"))
        gate.release("backup")

    def test_symlinks_are_not_followed_or_deleted_through(self):
        outside = Path(self._tmp.name) / "outside-secret.txt"
        outside.write_bytes(b"secret")
        link = self.root / "tools" / "cache" / "outside-link"
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError):
            self.skipTest("Symbolic links are not available on this platform.")
        snap = self.manager.snapshot()
        cache = self.items(snap)["tools-cache"]
        self.assertEqual(cache["bytes"], 1500)
        self.assertEqual(cache["file_count"], 2)
        result = self.manager.clean(["tools-cache"])
        self.assertTrue(result["ok"])
        self.assertTrue(outside.is_file())
        self.assertEqual(outside.read_bytes(), b"secret")
        self.assertFalse((self.root / "tools" / "cache" / "qemu-setup.exe").exists())

        # A link inside a removable folder is unlinked, not followed.
        folder = self.root / "tmp" / "trash" / "old-trash"
        os.symlink(outside, folder / "outside-link")
        _age_tree(folder, 48)
        result = self.manager.clean(["tmp-trash"])
        self.assertTrue(result["ok"])
        self.assertFalse(folder.exists())
        self.assertEqual(outside.read_bytes(), b"secret")


if __name__ == "__main__":
    unittest.main()
