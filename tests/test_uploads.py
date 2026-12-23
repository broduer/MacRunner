"""Tests for resumable upload sessions."""

import io
import os
import tempfile
import time
import unittest
from pathlib import Path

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
