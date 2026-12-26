"""Tests for resumable upload sessions."""

import http.client
import io
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macrunner.uploads import UploadStore
from macrunner.util import AppError


class UploadStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.store = UploadStore(self.data_dir)

    def tearDown(self):
        self._tmp.cleanup()

    def begin_file(self, name="My App.dmg", store=None):
        return (store or self.store).create("file", name)

    def test_create_defaults_and_file_status_before_upload(self):
        created = self.begin_file()
        self.assertEqual(created["kind"], "file")
        self.assertEqual(created["filename"], "My App.dmg")
        self.assertEqual(created["chunk_size"], 2 * 1024 * 1024)
        self.assertEqual(created["max_bytes"], self.store.max_bytes)
        self.assertRegex(created["session_id"], r"^[a-f0-9]{24}$")
        info = self.store.status(created["session_id"])
        self.assertEqual(info["total_bytes"], 0)
        self.assertEqual(info["files"]["My App.dmg"], {"uploaded": 0, "complete": False, "total": None})

    def test_chunked_upload_resume_and_offset_mismatch(self):
        session_id = self.begin_file()["session_id"]
        first = self.store.write_chunk(session_id, None, 0, io.BytesIO(b"hello"), 5, total=11)
        self.assertEqual(first, {"ok": True, "received": 5, "uploaded": 5, "complete": False, "total": 11})
        info = self.store.status(session_id)
        self.assertEqual(info["total_bytes"], 5)
        self.assertEqual(info["files"]["My App.dmg"], {"uploaded": 5, "complete": False, "total": 11})

        with self.assertRaises(AppError) as ctx:
            self.store.write_chunk(session_id, None, 3, io.BytesIO(b"xx"), 2, total=11)
        self.assertEqual(ctx.exception.code, "upload_offset_mismatch")
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(getattr(ctx.exception, "uploaded", None), 5)

        second = self.store.write_chunk(session_id, None, 5, io.BytesIO(b" world"), 6, total=11)
        self.assertEqual(second, {"ok": True, "received": 6, "uploaded": 11, "complete": True, "total": 11})
        target = self.data_dir / "tmp" / "uploads" / session_id / "files" / "My App.dmg"
        self.assertEqual(target.read_bytes(), b"hello world")
        self.assertFalse((target.parent / ".My App.dmg.upload.part").exists())
        info = self.store.status(session_id)
        self.assertEqual(info["total_bytes"], 11)
        self.assertEqual(info["files"]["My App.dmg"], {"uploaded": 11, "complete": True, "total": 11})

    def test_early_stream_keeps_partial_for_resume(self):
        session_id = self.begin_file("broken.bin")["session_id"]
        with self.assertRaises(AppError) as ctx:
            self.store.write_chunk(session_id, None, 0, io.BytesIO(b"abc"), 10, total=10)
        self.assertEqual(ctx.exception.code, "upload_incomplete")
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(getattr(ctx.exception, "uploaded", None), 3)
        info = self.store.status(session_id)
        self.assertEqual(info["files"]["broken.bin"]["uploaded"], 3)
        self.assertFalse(info["files"]["broken.bin"]["complete"])

        second = self.store.write_chunk(session_id, None, 3, io.BytesIO(b"defghij"), 7, total=10)
        self.assertTrue(second["complete"])
        target = self.data_dir / "tmp" / "uploads" / session_id / "files" / "broken.bin"
        self.assertEqual(target.read_bytes(), b"abcdefghij")

    def test_connection_reset_maps_to_incomplete_for_resume(self):
        session_id = self.begin_file("reset.bin")["session_id"]

        class ResettingReader(io.BytesIO):
            def read(self, size=-1):
                if self.tell() == 0:
                    chunk = super().read(3)
                    self.seek(3)
                    return chunk
                raise ConnectionResetError("connection reset by peer")

        with self.assertRaises(AppError) as ctx:
            self.store.write_chunk(session_id, None, 0, ResettingReader(b"abcdef"), 6, total=6)
        self.assertEqual(ctx.exception.code, "upload_incomplete")
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(getattr(ctx.exception, "uploaded", None), 3)
        info = self.store.status(session_id)
        self.assertEqual(info["files"]["reset.bin"]["uploaded"], 3)

    def test_zero_length_file_finalizes(self):
        session_id = self.begin_file("empty.bin")["session_id"]
        result = self.store.write_chunk(session_id, None, 0, io.BytesIO(b""), 0, total=0)
        self.assertEqual(result, {"ok": True, "received": 0, "uploaded": 0, "complete": True, "total": 0})
        target = self.data_dir / "tmp" / "uploads" / session_id / "files" / "empty.bin"
        self.assertTrue(target.is_file())
        self.assertEqual(target.stat().st_size, 0)
        self.assertTrue(self.store.status(session_id)["files"]["empty.bin"]["complete"])

    def test_explicit_finish_file(self):
        session_id = self.begin_file("manual.bin")["session_id"]
        first = self.store.write_chunk(session_id, None, 0, io.BytesIO(b"abcd"), 4)
        self.assertFalse(first["complete"])
        self.assertNotIn("total", first)
        with self.assertRaises(AppError) as ctx:
            self.store.finish_file(session_id, None, 5)
        self.assertEqual(ctx.exception.code, "upload_offset_mismatch")
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(getattr(ctx.exception, "uploaded", None), 4)
        done = self.store.finish_file(session_id, None, 4)
        self.assertEqual(done, {"ok": True, "uploaded": 4, "complete": True, "total": 4})
        target = self.data_dir / "tmp" / "uploads" / session_id / "files" / "manual.bin"
        self.assertEqual(target.read_bytes(), b"abcd")

        other = self.begin_file("missing.bin")["session_id"]
        with self.assertRaises(AppError) as ctx:
            self.store.finish_file(other, None, 0)
        self.assertEqual(ctx.exception.code, "upload_missing")
        self.assertEqual(ctx.exception.status, 404)

    def test_legacy_write_file_and_prepare_commit(self):
        created = self.expect_created(self.store.create("file", "..\\..\\My App.dmg"))
        session_id = created["session_id"]
        written = self.store.write_file(session_id, None, io.BytesIO(b"fake dmg bytes"), 14)
        self.assertEqual(written, 14)
        meta, source, directory = self.store.prepare_commit(session_id)
        self.assertEqual(meta["filename"], "My App.dmg")
        self.assertEqual(source.read_bytes(), b"fake dmg bytes")
        self.assertEqual(directory, self.data_dir / "tmp" / "uploads" / session_id)
        self.assertEqual(self.store.status(session_id)["total_bytes"], 14)

        empty_session = self.begin_file("empty.dmg")["session_id"]
        self.assertEqual(self.store.write_file(empty_session, None, io.BytesIO(b""), 0), 0)
        self.assertTrue(self.store.prepare_commit(empty_session)[1].is_file())

    def expect_created(self, created):
        self.assertRegex(created["session_id"], r"^[a-f0-9]{24}$")
        return created

    def test_folder_chunks_traversal_ignored_partial_on_commit(self):
        created = self.store.create("folder", "My.app")
        session_id = created["session_id"]
        files_dir = self.data_dir / "tmp" / "uploads" / session_id / "files"
        for bad_path in ("../evil.txt", "/etc/passwd", "Contents/../../evil.txt", "a\\..\\b.txt", "a//b.txt", "C:/evil.txt"):
            with self.subTest(path=bad_path):
                with self.assertRaises(AppError) as ctx:
                    self.store.write_chunk(session_id, bad_path, 0, io.BytesIO(b"evil"), 4, total=4)
                self.assertEqual(ctx.exception.code, "invalid_path")
        self.assertEqual([path for path in files_dir.rglob("*") if path.is_file()], [])

        done = self.store.write_chunk(session_id, "Contents/Info.plist", 0, io.BytesIO(b"<plist/>"), 8, total=8)
        self.assertTrue(done["complete"])
        partial = self.store.write_chunk(session_id, "Contents/MacOS/App", 0, io.BytesIO(b"part"), 4, total=10)
        self.assertFalse(partial["complete"])
        meta, source, _directory = self.store.prepare_commit(session_id)
        self.assertEqual(meta["kind"], "folder")
        self.assertTrue((source / "Contents" / "Info.plist").is_file())
        self.assertFalse((source / "Contents" / "MacOS" / "App").exists())

        info = self.store.status(session_id)
        self.assertEqual(info["total_bytes"], 12)
        self.assertEqual(info["files"]["Contents/Info.plist"], {"uploaded": 8, "complete": True, "total": 8})
        self.assertEqual(info["files"]["Contents/MacOS/App"], {"uploaded": 4, "complete": False, "total": 10})
        only = self.store.status(session_id, "Contents/Info.plist")
        self.assertEqual(list(only["files"]), ["Contents/Info.plist"])
        self.assertEqual(only["total_bytes"], 12)

        with self.assertRaises(AppError) as ctx:
            self.store.status(session_id, "../outside.txt")
        self.assertEqual(ctx.exception.code, "invalid_path")

        self.store.discard(session_id)
        with self.assertRaises(AppError) as ctx:
            self.store.status(session_id)
        self.assertEqual(ctx.exception.code, "upload_not_found")
        self.assertEqual(ctx.exception.status, 404)

    def test_folder_requires_safe_relative_path(self):
        session_id = self.store.create("folder", "My.app")["session_id"]
        with self.assertRaises(AppError) as ctx:
            self.store.write_chunk(session_id, None, 0, io.BytesIO(b"x"), 1, total=1)
        self.assertEqual(ctx.exception.code, "invalid_path")
        with self.assertRaises(AppError) as ctx:
            self.store.status(session_id, "../x")
        self.assertEqual(ctx.exception.code, "invalid_path")

    def test_folder_only_partial_files_cannot_commit(self):
        session_id = self.store.create("folder", "My.app")["session_id"]
        self.store.write_chunk(session_id, "Contents/Info.plist", 0, io.BytesIO(b"ab"), 2, total=5)
        with self.assertRaises(AppError) as ctx:
            self.store.prepare_commit(session_id)
        self.assertEqual(ctx.exception.code, "upload_missing")
        self.assertIn("empty", ctx.exception.message)

    def test_max_bytes_enforced_across_files_and_restarts(self):
        store = UploadStore(self.data_dir, max_bytes=10)
        session_id = store.create("folder", "My.app")["session_id"]
        partial = store.write_chunk(session_id, "one.bin", 0, io.BytesIO(b"12345678"), 8, total=9)
        self.assertFalse(partial["complete"])
        restarted = store.write_chunk(session_id, "one.bin", 0, io.BytesIO(b"12345"), 5, total=5)
        self.assertTrue(restarted["complete"])
        files_dir = self.data_dir / "tmp" / "uploads" / session_id / "files"
        self.assertEqual((files_dir / "one.bin").read_bytes(), b"12345")

        with self.assertRaises(AppError) as ctx:
            store.write_chunk(session_id, "two.bin", 0, io.BytesIO(b"123456"), 6, total=6)
        self.assertEqual(ctx.exception.code, "upload_too_large")
        self.assertEqual(ctx.exception.status, 413)
        with self.assertRaises(AppError) as ctx:
            store.write_chunk(session_id, "tiny.bin", 0, io.BytesIO(b"x" * 11), 11, total=11)
        self.assertEqual(ctx.exception.code, "upload_too_large")
        self.assertEqual(ctx.exception.status, 413)
        self.assertFalse((files_dir / "two.bin").exists())
        self.assertEqual(store.status(session_id)["total_bytes"], 5)

    def test_chunk_past_declared_total_is_rejected_without_changing_partial(self):
        session_id = self.begin_file("size.bin")["session_id"]
        self.store.write_chunk(session_id, None, 0, io.BytesIO(b"1234"), 4, total=8)
        with self.assertRaises(AppError) as ctx:
            self.store.write_chunk(session_id, None, 4, io.BytesIO(b"56789"), 5, total=8)
        self.assertEqual(ctx.exception.code, "upload_size_mismatch")
        self.assertEqual(self.store.status(session_id)["files"]["size.bin"]["uploaded"], 4)

    def test_restart_keeps_previous_complete_file_until_new_upload_finishes(self):
        session_id = self.begin_file("app.bin")["session_id"]
        self.store.write_chunk(session_id, None, 0, io.BytesIO(b"version-one"), 11, total=11)
        target = self.data_dir / "tmp" / "uploads" / session_id / "files" / "app.bin"
        self.store.write_chunk(session_id, None, 0, io.BytesIO(b"v2"), 2, total=5)
        self.assertEqual(target.read_bytes(), b"version-one")
        info = self.store.status(session_id)
        self.assertEqual(info["files"]["app.bin"]["uploaded"], 2)
        self.assertFalse(info["files"]["app.bin"]["complete"])
        self.assertEqual(info["total_bytes"], 13)
        self.store.write_chunk(session_id, None, 2, io.BytesIO(b"-ok"), 3, total=5)
        self.assertEqual(target.read_bytes(), b"v2-ok")
        self.assertEqual(self.store.status(session_id)["total_bytes"], 5)

    def test_cleanup_stale_and_discard(self):
        old_id = self.begin_file("old.dmg")["session_id"]
        fresh_id = self.begin_file("fresh.dmg")["session_id"]
        old_dir = self.data_dir / "tmp" / "uploads" / old_id
        old_time = time.time() - 48 * 3600
        os.utime(old_dir, (old_time, old_time))
        self.store.cleanup_stale(24)
        with self.assertRaises(AppError) as ctx:
            self.store.status(old_id)
        self.assertEqual(ctx.exception.code, "upload_not_found")
        self.assertTrue((self.data_dir / "tmp" / "uploads" / fresh_id / "meta.json").is_file())
        self.store.discard(fresh_id)
        self.assertFalse((self.data_dir / "tmp" / "uploads" / fresh_id).exists())
        self.store.discard("../not-a-session")

    def age_session(self, session_id, hours=48):
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        timestamp = time.time() - hours * 3600
        for path in reversed(sorted([session_dir, *session_dir.rglob("*")])):
            os.utime(path, (timestamp, timestamp))
        return session_dir

    def test_expired_upload_session_is_removed(self):
        session_id = self.begin_file("old.dmg")["session_id"]
        self.store.write_chunk(session_id, None, 0, io.BytesIO(b"old-bytes"), 9, total=9)
        session_dir = self.age_session(session_id)
        removed = self.store.cleanup_stale()
        self.assertEqual(removed, 1)
        self.assertFalse(session_dir.exists())
        with self.assertRaises(AppError) as ctx:
            self.store.status(session_id)
        self.assertEqual(ctx.exception.code, "upload_not_found")
        self.assertEqual(ctx.exception.status, 404)
        self.assertIn("expired", ctx.exception.message.lower())
        self.assertEqual(self.store.cleanup_stale(), 0)

        # An expired session is also rejected and removed on its next request.
        late_id = self.begin_file("late.dmg")["session_id"]
        self.store.write_chunk(late_id, None, 0, io.BytesIO(b"late"), 4)
        late_dir = self.age_session(late_id)
        with self.assertRaises(AppError) as ctx:
            self.store.write_chunk(late_id, None, 4, io.BytesIO(b"!"), 1, total=5)
        self.assertEqual(ctx.exception.code, "upload_not_found")
        self.assertEqual(ctx.exception.status, 404)
        self.assertFalse(late_dir.exists())

    def test_session_still_in_use_survives_cleanup_pass(self):
        active_id = self.begin_file("active.dmg")["session_id"]
        self.store.write_chunk(active_id, None, 0, io.BytesIO(b"part"), 4, total=9)
        # The last activity on this session is inside the 24 hour limit.
        active_dir = self.age_session(active_id, hours=23)
        # New data arrives before the cleanup pass; this refreshes the session time.
        second = self.store.write_chunk(active_id, None, 4, io.BytesIO(b"-mo"), 3, total=9)
        self.assertFalse(second["complete"])

        idle_id = self.begin_file("idle.dmg")["session_id"]
        self.store.write_chunk(idle_id, None, 0, io.BytesIO(b"gone"), 4, total=4)
        self.age_session(idle_id)

        removed = self.store.cleanup_stale()
        self.assertEqual(removed, 1)
        self.assertTrue(active_dir.is_dir())
        self.assertFalse((self.data_dir / "tmp" / "uploads" / idle_id).exists())
        self.assertEqual(self.store.status(active_id)["total_bytes"], 7)
        done = self.store.write_chunk(active_id, None, 7, io.BytesIO(b"re"), 2, total=9)
        self.assertTrue(done["complete"])
        self.assertEqual((active_dir / "files" / "active.dmg").read_bytes(), b"part-more")

    def test_active_sessions_report_size_age_and_expiry(self):
        live_id = self.begin_file("live.dmg")["session_id"]
        self.store.write_chunk(live_id, None, 0, io.BytesIO(b"12345"), 5, total=50)
        live_dir = self.data_dir / "tmp" / "uploads" / live_id
        stamp = time.time() - 2 * 3600
        os.utime(live_dir, (stamp, stamp))
        mtime = live_dir.stat().st_mtime
        folder_id = self.store.create("folder", "My.app")["session_id"]
        self.store.write_chunk(folder_id, "Contents/Info.plist", 0, io.BytesIO(b"<plist/>"), 8, total=8)
        expired_id = self.begin_file("gone.dmg")["session_id"]
        expired_dir = self.age_session(expired_id, hours=48)

        active = self.store.active_sessions()
        by_id = {item["session_id"]: item for item in active}
        self.assertEqual(set(by_id), {live_id, folder_id})
        live = by_id[live_id]
        self.assertEqual(live["filename"], "live.dmg")
        self.assertEqual(live["kind"], "file")
        self.assertEqual(live["bytes"], 5)
        self.assertEqual(live["file_count"], 1)
        self.assertGreaterEqual(live["age_seconds"], 0)
        self.assertTrue(live["created_at"])
        expected = (
            datetime.fromtimestamp(mtime + self.store.max_age_hours * 3600, timezone.utc)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )
        self.assertEqual(live["expires_at"], expected)
        folder = by_id[folder_id]
        self.assertEqual(folder["kind"], "folder")
        self.assertEqual(folder["bytes"], 8)
        self.assertTrue(expired_dir.is_dir())

        removed = self.store.remove_session(live_id)
        self.assertEqual(removed["removed"], live_id)
        self.assertEqual(removed["filename"], "live.dmg")
        self.assertEqual(removed["removed_bytes"], 5)
        self.assertEqual(removed["removed_files"], 1)
        self.assertFalse(live_dir.exists())
        self.assertEqual([item["session_id"] for item in self.store.active_sessions()], [folder_id])

    def test_claimed_expired_session_stays_visible_and_survives_cleanup_card(self):
        from macrunner.storage import StorageManager

        session_id = self.begin_file("Long job.dmg")["session_id"]
        self.store.write_chunk(session_id, None, 0, io.BytesIO(b"part"), 4, total=10)
        session_dir = self.age_session(session_id, hours=48)
        old = time.time() - 48 * 3600
        for path in [session_dir, *session_dir.rglob("*")]:
            os.utime(path, (old, old))
        self.store.claim_owner(session_id, "Long job.dmg")

        row = self.store.active_sessions()[0]
        self.assertTrue(row["in_use"])
        self.assertEqual(row["job_name"], "Long job.dmg")
        manager = StorageManager(self.data_dir, uploads=self.store, upload_max_age_hours=24)
        items = {item["id"]: item for item in manager.snapshot()["items"]}
        self.assertNotIn("stale-uploads", items)
        result = manager.clean(["stale-uploads"])
        self.assertEqual(result["removed_bytes"], 0)
        self.assertTrue(session_dir.is_dir())

        self.store.release_owner(session_id)
        self.assertEqual(self.store.active_sessions(), [])
        items = {item["id"]: item for item in manager.snapshot()["items"]}
        self.assertIn("stale-uploads", items)
        result = manager.clean(["stale-uploads"])
        self.assertEqual(result["removed_ids"], ["stale-uploads"])
        self.assertFalse(session_dir.exists())

    def test_claimed_session_shows_in_use_and_blocks_remove_until_released(self):
        session_id = self.begin_file("Busy.dmg")["session_id"]
        self.store.write_chunk(session_id, None, 0, io.BytesIO(b"abc"), 3, total=10)
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        self.store.claim_owner(session_id, "Busy.dmg")

        row = self.store.active_sessions()[0]
        self.assertTrue(row["in_use"])
        self.assertEqual(row["job_name"], "Busy.dmg")
        self.assertEqual(self.store.owner_of(session_id), "Busy.dmg")
        with self.assertRaises(AppError) as ctx:
            self.store.remove_session(session_id)
        self.assertEqual(ctx.exception.code, "upload_in_use")
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("Busy.dmg", ctx.exception.message)
        self.assertTrue(session_dir.is_dir())

        self.store.release_owner(session_id)
        row = self.store.active_sessions()[0]
        self.assertFalse(row["in_use"])
        self.assertEqual(row["job_name"], "")
        removed = self.store.remove_session(session_id)
        self.assertEqual(removed["removed"], session_id)
        self.assertFalse(session_dir.exists())

    def test_upload_lease_blocks_remove_and_shows_in_use_until_released(self):
        session_id = self.begin_file("Lease.dmg")["session_id"]
        self.store.write_chunk(session_id, None, 0, io.BytesIO(b"part"), 4, total=10)
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        with mock.patch("macrunner.uploads.time.time", return_value=1000.0):
            result = self.store.acquire_lease(session_id, "Lease.dmg", timeout_seconds=20)
            self.assertTrue(result["leased"])
            self.assertEqual(result["job_name"], "Lease.dmg")
            self.assertEqual(self.store.lease_of(session_id), "Lease.dmg")
            self.assertEqual(self.store.owner_of(session_id), "Lease.dmg")
            row = self.store.active_sessions()[0]
            self.assertTrue(row["in_use"])
            self.assertEqual(row["job_name"], "Lease.dmg")
            self.assertEqual(self.store.cleanup_stale(), 0)
            with self.assertRaises(AppError) as ctx:
                self.store.remove_session(session_id)
            self.assertEqual(ctx.exception.code, "upload_in_use")
            self.assertEqual(ctx.exception.status, 409)
            self.assertIn("Lease.dmg", ctx.exception.message)
            self.assertTrue(session_dir.is_dir())

            self.assertTrue(self.store.release_lease(session_id))
            self.assertFalse(self.store.release_lease(session_id))
            self.assertEqual(self.store.lease_of(session_id), "")
            self.assertFalse(self.store.active_sessions()[0]["in_use"])
            removed = self.store.remove_session(session_id)
            self.assertEqual(removed["removed"], session_id)
            self.assertFalse(session_dir.exists())

    def test_upload_lease_expires_without_renew(self):
        session_id = self.begin_file("Abandoned.dmg")["session_id"]
        self.store.write_chunk(session_id, None, 0, io.BytesIO(b"part"), 4, total=10)
        with mock.patch("macrunner.uploads.time.time", return_value=1000.0):
            self.assertTrue(self.store.acquire_lease(session_id, "Abandoned.dmg", timeout_seconds=20)["leased"])
        with mock.patch("macrunner.uploads.time.time", return_value=1021.0):
            self.assertEqual(self.store.lease_of(session_id), "")
            row = self.store.active_sessions()[0]
            self.assertFalse(row["in_use"])
            self.assertEqual(row["job_name"], "")
            self.assertEqual(self.store.owner_of(session_id), "")
            removed = self.store.remove_session(session_id)
            self.assertEqual(removed["removed"], session_id)

    def test_claim_replaces_upload_lease_and_blocks_late_renew(self):
        session_id = self.begin_file("Claimed.dmg")["session_id"]
        self.store.acquire_lease(session_id, "Claimed.dmg", timeout_seconds=20)
        self.store.claim_owner(session_id, "Claimed.dmg")
        self.assertEqual(self.store.lease_of(session_id), "")
        self.assertEqual(self.store.owner_of(session_id), "Claimed.dmg")
        late = self.store.acquire_lease(session_id, "Claimed.dmg", timeout_seconds=20)
        self.assertFalse(late["leased"])
        self.assertEqual(late["job_name"], "Claimed.dmg")
        self.assertEqual(self.store.lease_of(session_id), "")
        self.store.release_owner(session_id)
        self.assertEqual(self.store.owner_of(session_id), "")
        self.store.remove_session(session_id)

    def test_claimed_session_survives_stale_cleanup_until_released(self):
        session_id = self.begin_file("Running.dmg")["session_id"]
        session_dir = self.age_session(session_id)
        self.store.claim_owner(session_id, "Running.dmg")
        try:
            self.assertEqual(self.store.cleanup_stale(), 0)
            self.assertTrue(session_dir.is_dir())
        finally:
            self.store.release_owner(session_id)
        self.assertEqual(self.store.cleanup_stale(), 1)
        self.assertFalse(session_dir.exists())

    def test_restart_cleans_old_upload_sessions_and_keeps_recent(self):
        from macrunner.server import AppContext

        old_id = self.begin_file("old.dmg")["session_id"]
        self.store.write_chunk(old_id, None, 0, io.BytesIO(b"old"), 3, total=3)
        old_dir = self.age_session(old_id)
        fresh_id = self.begin_file("fresh.dmg")["session_id"]
        self.store.write_chunk(fresh_id, None, 0, io.BytesIO(b"new"), 3)
        fresh_dir = self.data_dir / "tmp" / "uploads" / fresh_id

        context = AppContext(self.data_dir)
        self.assertFalse(old_dir.exists())
        self.assertTrue((fresh_dir / "meta.json").is_file())
        self.assertEqual((fresh_dir / "files" / ".fresh.dmg.upload.part").read_bytes(), b"new")
        self.assertEqual(context.uploads.status(fresh_id)["total_bytes"], 3)

    def test_upload_ttl_env_out_of_range_values_are_clamped(self):
        cases = (
            ("-5", 1.0),
            ("0", 1.0),
            ("0.5", 1.0),
            ("720.5", 720.0),
            ("9999", 720.0),
            ("inf", 720.0),
            ("-inf", 1.0),
            ("nan", 24.0),
            ("   ", 24.0),
        )
        for raw, expected in cases:
            with self.subTest(value=raw):
                with mock.patch.dict(os.environ, {"MACRUNNER_UPLOAD_TTL_HOURS": raw}):
                    self.assertEqual(UploadStore(self.data_dir).max_age_hours, expected)

    def test_upload_ttl_env_sets_session_limit(self):
        with mock.patch.dict(os.environ, {"MACRUNNER_UPLOAD_TTL_HOURS": "2"}):
            self.assertEqual(UploadStore(self.data_dir).max_age_hours, 2.0)
        with mock.patch.dict(os.environ, {"MACRUNNER_UPLOAD_TTL_HOURS": "not-a-number"}):
            self.assertEqual(UploadStore(self.data_dir).max_age_hours, 24.0)
        with mock.patch.dict(os.environ, {"MACRUNNER_UPLOAD_TTL_HOURS": "0"}):
            self.assertEqual(UploadStore(self.data_dir).max_age_hours, 1.0)
        with mock.patch.dict(os.environ, {"MACRUNNER_UPLOAD_TTL_HOURS": "9999"}):
            self.assertEqual(UploadStore(self.data_dir).max_age_hours, 720.0)

    def test_session_expires_while_cleanup_timer_runs(self):
        real_time = time.time
        clock = {"now": real_time()}
        with mock.patch("macrunner.uploads.time", SimpleNamespace(time=lambda: clock["now"])):
            store = UploadStore(self.data_dir, max_age_hours=1.0)
            session_id = store.create("file", "running.dmg")["session_id"]
            store.write_chunk(session_id, None, 0, io.BytesIO(b"part"), 4, total=10)
            session_dir = self.data_dir / "tmp" / "uploads" / session_id
            stop = store.start_cleanup_timer(0.05)
            try:
                time.sleep(0.15)
                self.assertTrue(session_dir.is_dir())
                self.assertEqual(len(store.active_sessions()), 1)
                clock["now"] += 2 * 3600
                deadline = real_time() + 2.0
                while session_dir.exists() and real_time() < deadline:
                    time.sleep(0.02)
                self.assertFalse(session_dir.exists())
                self.assertEqual(store.active_sessions(), [])
                with self.assertRaises(AppError) as ctx:
                    store.status(session_id)
                self.assertEqual(ctx.exception.code, "upload_not_found")
                self.assertEqual(ctx.exception.status, 404)
            finally:
                stop.set()

    def test_remove_now_waits_for_an_upload_in_progress_and_deletes_files(self):
        session_id = self.begin_file("uploading.dmg")["session_id"]
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        started = threading.Event()
        release = threading.Event()

        class BlockingReader(io.BytesIO):
            def read(self, size=-1):
                started.set()
                release.wait(3)
                return super().read(size)

        upload_result: dict[str, object] = {}

        def upload() -> None:
            try:
                upload_result["chunk"] = self.store.write_chunk(
                    session_id, None, 0, BlockingReader(b"12345678"), 8, total=8
                )
            except Exception as exc:  # pragma: no cover - asserted below
                upload_result["error"] = exc

        uploader = threading.Thread(target=upload)
        uploader.start()
        self.assertTrue(started.wait(2))
        remove_result: dict[str, object] = {}

        def remove() -> None:
            try:
                remove_result["value"] = self.store.remove_session(session_id)
            except Exception as exc:  # pragma: no cover - asserted below
                remove_result["error"] = exc

        remover = threading.Thread(target=remove)
        remover.start()
        time.sleep(0.1)
        self.assertTrue(remover.is_alive())
        self.assertTrue(session_dir.is_dir())
        release.set()
        uploader.join(2)
        remover.join(2)
        self.assertFalse(uploader.is_alive())
        self.assertFalse(remover.is_alive())
        self.assertNotIn("error", upload_result, upload_result.get("error"))
        self.assertTrue(upload_result["chunk"]["complete"])
        self.assertNotIn("error", remove_result, remove_result.get("error"))
        self.assertEqual(remove_result["value"]["removed"], session_id)
        self.assertEqual(remove_result["value"]["removed_bytes"], 8)
        self.assertEqual(remove_result["value"]["removed_files"], 1)
        self.assertFalse(session_dir.exists())
        with self.assertRaises(AppError) as ctx:
            self.store.write_chunk(session_id, None, 0, io.BytesIO(b"x"), 1, total=1)
        self.assertEqual(ctx.exception.code, "upload_not_found")
        self.assertEqual(ctx.exception.status, 404)

    def test_server_cleanup_timer_removes_session_that_expires_while_running(self):
        from macrunner.server import ACCESS_KEY_HEADER, AppContext, make_server

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            context = AppContext(data_dir)
            with mock.patch("macrunner.uploads.UPLOAD_CLEANUP_INTERVAL_SECONDS", 0.05):
                server = make_server("127.0.0.1", 0, app_context=context)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                created = context.uploads.create("file", "Live.dmg")
                session_id = created["session_id"]
                context.uploads.write_chunk(session_id, None, 0, io.BytesIO(b"part"), 4, total=10)
                session_dir = data_dir / "tmp" / "uploads" / session_id
                self.assertTrue(session_dir.is_dir())
                old = time.time() - 48 * 3600
                os.utime(session_dir, (old, old))
                deadline = time.time() + 3
                while session_dir.exists() and time.time() < deadline:
                    time.sleep(0.02)
                self.assertFalse(session_dir.exists())
                host, port = server.server_address
                connection = http.client.HTTPConnection(host, port, timeout=10)
                try:
                    connection.request(
                        "GET",
                        f"/api/install/upload/{session_id}",
                        headers={ACCESS_KEY_HEADER: server.access_key},
                    )
                    response = connection.getresponse()
                    body = json.loads(response.read().decode("utf-8"))
                finally:
                    connection.close()
                self.assertEqual(response.status, 404)
                self.assertEqual(body["error"]["code"], "upload_not_found")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(5)
                context.runtime.close()

    def test_cleanup_timer_removes_expired_sessions_while_server_runs(self):
        old_id = self.begin_file("timer-old.dmg")["session_id"]
        fresh_id = self.begin_file("timer-fresh.dmg")["session_id"]
        self.age_session(old_id)
        old_dir = self.data_dir / "tmp" / "uploads" / old_id
        stop = self.store.start_cleanup_timer(0.05)
        try:
            deadline = time.time() + 3
            while old_dir.exists() and time.time() < deadline:
                time.sleep(0.02)
            self.assertFalse(old_dir.exists())
            self.assertTrue((self.data_dir / "tmp" / "uploads" / fresh_id / "meta.json").is_file())
        finally:
            stop.set()

    def test_invalid_requests_and_arguments(self):
        for kind, filename, code in (
            ("zip", "a.zip", "invalid_upload"),
            ("file", "", "invalid_filename"),
            ("file", "   ", "invalid_filename"),
        ):
            with self.subTest(kind=kind, filename=filename):
                with self.assertRaises(AppError) as ctx:
                    self.store.create(kind, filename)
                self.assertEqual(ctx.exception.code, code)

        for session_id in ("bad-id", "a" * 24):
            with self.assertRaises(AppError) as ctx:
                self.store.status(session_id)
            self.assertEqual(ctx.exception.code, "upload_not_found")
            self.assertEqual(ctx.exception.status, 404)

        session_id = self.begin_file("valid.dmg")["session_id"]
        bad_args = (
            {"offset": -1, "length": 1, "total": None},
            {"offset": True, "length": 1, "total": None},
            {"offset": 0, "length": -1, "total": None},
            {"offset": 0, "length": 1, "total": -1},
        )
        for args in bad_args:
            with self.subTest(args=args):
                with self.assertRaises(AppError):
                    self.store.write_chunk(session_id, None, args["offset"], io.BytesIO(b"x"), args["length"], total=args["total"])
        with self.assertRaises(AppError) as ctx:
            self.store.finish_file(session_id, None, -1)
        self.assertEqual(ctx.exception.code, "invalid_offset")


if __name__ == "__main__":
    unittest.main()
