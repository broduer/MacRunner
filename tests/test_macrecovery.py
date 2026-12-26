"""Tests for Apple recovery protocol parsing, download, and verification."""

import hashlib
import struct
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from macrunner import macrecovery
from macrunner.macrecovery import (
    CHUNK,
    CHUNKLIST_HEADER,
    CHUNKLIST_HEADER_SIZE,
    CHUNK_SIZE,
    RecoveryError,
    _chunklist_header_and_chunks,
    _content_range_start,
    _download_asset,
    _download_verified_image,
    _verified_part_prefix,
    fetch_recovery_image,
    get_session,
    parse_image_info,
    request_image_info,
    verify_chunklist,
    verify_image,
)

INFO_TEXT = "\n".join(
    [
        "AP: 696-08090",
        "AU: https://oscdn.apple.com/content/downloads/test/BaseSystem.dmg",
        "AH: " + "ab" * 32,
        "AT: token-image",
        "CU: https://oscdn.apple.com/content/downloads/test/BaseSystem.chunklist",
        "CH: " + "cd" * 32,
        "CT: token-chunk",
        "Id: extra-field",
        "",
    ]
)


class FakeResponse:
    def __init__(self, body=b"", headers=None, status=200, max_read=None):
        self._body = bytes(body)
        self._pos = 0
        self.headers = dict(headers or {})
        self.status = status
        self.max_read = max_read
        self.closed = False
        self.read_calls = 0

    def read(self, amount=-1):
        self.read_calls += 1
        if self._pos >= len(self._body):
            return b""
        if amount is None or amount < 0:
            amount = len(self._body) - self._pos
        if self.max_read is not None:
            amount = min(amount, self.max_read)
        data = self._body[self._pos : self._pos + amount]
        self._pos += len(data)
        return data

    def close(self):
        self.closed = True


class FakeOpener:
    def __init__(self, router):
        self.router = router
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append((request, timeout))
        result = self.router(request)
        if isinstance(result, BaseException):
            raise result
        return result


def header_dict(request) -> dict:
    return {key.lower(): value for key, value in request.header_items()}


def build_chunklist(
    chunks,
    *,
    signature_method=1,
    signature=b"\x01" * 256,
    magic=b"CNKL",
    file_version=1,
    chunk_method=1,
    chunk_count=None,
    chunk_offset=CHUNKLIST_HEADER_SIZE,
    signature_offset=None,
) -> bytes:
    count = len(chunks) if chunk_count is None else chunk_count
    if signature_offset is None:
        signature_offset = chunk_offset + CHUNK_SIZE * len(chunks)
    header = CHUNKLIST_HEADER.pack(magic, CHUNKLIST_HEADER_SIZE, file_version, chunk_method, signature_method, count, chunk_offset, signature_offset)
    body = b"".join(CHUNK.pack(size, digest) for size, digest in chunks)
    return header + body + signature


def digest(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def recovery_info_router(session_cookie="session=abc123; path=/; HttpOnly"):
    def route(request):
        if request.full_url == "http://osrecovery.apple.com/":
            return FakeResponse(b"", headers={"Set-Cookie": [session_cookie, "other=1"]})
        if request.full_url.endswith("/InstallationPayload/RecoveryImage"):
            return FakeResponse(INFO_TEXT.encode("ascii"))
        raise AssertionError("unexpected request: " + request.full_url)

    return route


class ImageInfoTests(unittest.TestCase):
    def test_parse_image_info(self):
        info = parse_image_info(INFO_TEXT)
        self.assertEqual(info["AP"], "696-08090")
        self.assertEqual(info["AU"], "https://oscdn.apple.com/content/downloads/test/BaseSystem.dmg")
        self.assertEqual(info["CT"], "token-chunk")
        self.assertEqual(info["Id"], "extra-field")
        self.assertEqual(parse_image_info(INFO_TEXT.replace("\n", "\r\n"))["AP"], "696-08090")

    def test_parse_image_info_missing_fields(self):
        text = "\n".join(line for line in INFO_TEXT.splitlines() if not line.startswith(("CU:", "CT:")))
        with self.assertRaises(RecoveryError) as ctx:
            parse_image_info(text)
        self.assertIn("CU", ctx.exception.message)
        self.assertIn("CT", ctx.exception.message)
        with self.assertRaises(RecoveryError):
            parse_image_info("")

    def test_session_and_request_protocol(self):
        opener = FakeOpener(recovery_info_router())
        info = request_image_info("Mac-827FAC58A8FDFA22", "00000000000000000", "latest", opener=opener)
        self.assertEqual(info["AP"], "696-08090")
        self.assertEqual(len(opener.requests), 2)

        first, timeout = opener.requests[0]
        self.assertEqual(first.full_url, "http://osrecovery.apple.com/")
        self.assertEqual(first.get_method(), "GET")
        self.assertEqual(header_dict(first)["host"], "osrecovery.apple.com")
        self.assertEqual(header_dict(first)["user-agent"], "InternetRecovery/1.0")

        second, _timeout = opener.requests[1]
        self.assertEqual(second.full_url, "http://osrecovery.apple.com/InstallationPayload/RecoveryImage")
        self.assertEqual(second.get_method(), "POST")
        headers = header_dict(second)
        self.assertEqual(headers["host"], "osrecovery.apple.com")
        self.assertEqual(headers["cookie"], "session=abc123")
        self.assertEqual(headers["content-type"], "text/plain")
        lines = dict(line.split("=", 1) for line in second.data.decode("ascii").splitlines())
        self.assertEqual(set(lines), {"cid", "sn", "bid", "k", "fg", "os"})
        self.assertEqual(lines["bid"], "Mac-827FAC58A8FDFA22")
        self.assertEqual(lines["sn"], "00000000000000000")
        self.assertEqual(lines["os"], "latest")
        self.assertRegex(lines["cid"], r"^[0-9A-F]{16}$")
        self.assertRegex(lines["k"], r"^[0-9A-F]{64}$")
        self.assertRegex(lines["fg"], r"^[0-9A-F]{64}$")

    def test_validation_and_network_errors(self):
        opener = FakeOpener(lambda request: (_ for _ in ()).throw(AssertionError("must not be called")))
        with self.assertRaises(RecoveryError):
            request_image_info("not-a-board", opener=opener)
        with self.assertRaises(RecoveryError):
            request_image_info("Mac-827FAC58A8FDFA22", os_type="beta", opener=opener)
        self.assertEqual(opener.requests, [])

        def missing_cookie(request):
            return FakeResponse(b"", headers={})

        with self.assertRaises(RecoveryError) as ctx:
            get_session(FakeOpener(missing_cookie))
        self.assertIn("session", ctx.exception.message.lower())

        def http_error(request):
            return urllib.error.HTTPError(request.full_url, 503, "busy", {}, None)

        with self.assertRaises(RecoveryError) as ctx:
            get_session(FakeOpener(http_error))
        self.assertIn("503", ctx.exception.message)

        def url_error(request):
            return urllib.error.URLError("name resolution failed")

        with self.assertRaises(RecoveryError) as ctx:
            get_session(FakeOpener(url_error))
        self.assertIn("could not reach", ctx.exception.message.lower())

        def timeout_error(request):
            return TimeoutError("timed out")

        with self.assertRaises(RecoveryError) as ctx:
            get_session(FakeOpener(timeout_error))
        self.assertIn("timed out", ctx.exception.message.lower())

        def incomplete(request):
            if request.full_url == "http://osrecovery.apple.com/":
                return FakeResponse(b"", headers={"Set-Cookie": "session=ok"})
            return FakeResponse(b"AP: only-one\n")

        with self.assertRaises(RecoveryError) as ctx:
            request_image_info("Mac-827FAC58A8FDFA22", opener=FakeOpener(incomplete))
        self.assertIn("incomplete", ctx.exception.message.lower())

    def test_dict_headers_and_cookie_lists(self):
        def route(request):
            return FakeResponse(b"", headers={"set-cookie": ["a=1; path=/", "session=xyz; secure"]})

        self.assertEqual(get_session(FakeOpener(route)), "session=xyz")


class ChunklistTests(unittest.TestCase):
    def make_chunks(self, tmp: Path, payload: bytes = b"x" * 100):
        part_a = payload[:40]
        part_b = payload[40:]
        chunks = [(len(part_a), digest(part_a)), (len(part_b), digest(part_b))]
        path = tmp / "BaseSystem.chunklist"
        path.write_bytes(build_chunklist(chunks))
        return path, chunks

    def test_parse_synthetic_chunklist(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, chunks = self.make_chunks(Path(tmp))
            header_bytes, header, parsed = _chunklist_header_and_chunks(path)
            self.assertEqual(len(header_bytes), CHUNKLIST_HEADER_SIZE)
            self.assertEqual(header["signature_method"], 1)
            self.assertEqual(header["chunk_count"], 2)
            self.assertEqual(header["chunks_end"], CHUNKLIST_HEADER_SIZE + 2 * CHUNK_SIZE)
            self.assertEqual(header["signature_end"], header["chunks_end"] + 256)
            self.assertEqual(parsed, chunks)
            self.assertEqual(path.stat().st_size, header["signature_end"])

    def test_bad_chunklist_formats(self):
        chunks = [(10, digest(b"0123456789"))]
        cases = {
            "too small": b"CNKL",
            "magic": build_chunklist(chunks, magic=b"NOPE"),
            "version": build_chunklist(chunks, file_version=2),
            "method": build_chunklist(chunks, chunk_method=2),
            "signature method": build_chunklist(chunks, signature_method=3),
            "zero chunks": build_chunklist([], chunk_count=0),
            "offset": build_chunklist(chunks, chunk_offset=0x28),
            "signature offset": build_chunklist(chunks, signature_offset=0x100),
            "signature cut off": build_chunklist(chunks)[:-10],
        }
        with tempfile.TemporaryDirectory() as tmp:
            for label, blob in cases.items():
                with self.subTest(label=label):
                    path = Path(tmp) / "bad.chunklist"
                    path.write_bytes(blob)
                    with self.assertRaises(RecoveryError):
                        _chunklist_header_and_chunks(path)
            # A zero-size chunk is rejected during parsing.
            zero = Path(tmp) / "zero.chunklist"
            zero.write_bytes(build_chunklist([(0, digest(b""))]))
            with self.assertRaises(RecoveryError):
                _chunklist_header_and_chunks(zero)
            with self.assertRaises(RecoveryError):
                _chunklist_header_and_chunks(Path(tmp) / "missing.chunklist")

    def test_unsigned_and_forged_signatures_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            chunks = [(5, digest(b"12345"))]
            unsigned = Path(tmp) / "unsigned.chunklist"
            unsigned.write_bytes(build_chunklist(chunks, signature_method=2, signature=b"\x02" * 32))
            with self.assertRaises(RecoveryError) as ctx:
                verify_chunklist(unsigned)
            self.assertIn("not signed", ctx.exception.message.lower())

            forged = Path(tmp) / "forged.chunklist"
            forged.write_bytes(build_chunklist(chunks, signature=b"\x01" * 256))
            with self.assertRaises(RecoveryError) as ctx:
                verify_chunklist(forged)
            self.assertIn("signature is not valid", ctx.exception.message.lower())

            extra = Path(tmp) / "extra.chunklist"
            extra.write_bytes(build_chunklist(chunks) + b"\x00")
            with self.assertRaises(RecoveryError) as ctx:
                verify_chunklist(extra)
            self.assertIn("unexpected length", ctx.exception.message.lower())


class VerifyImageTests(unittest.TestCase):
    def test_verify_image_success(self):
        parts = [b"a" * 100, b"b" * 50, b"c" * 7]
        chunks = [(len(part), digest(part)) for part in parts]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "BaseSystem.dmg"
            path.write_bytes(b"".join(parts))
            progress = []
            verify_image(path, chunks, progress=lambda done, total: progress.append((done, total)))
            self.assertEqual(progress, [(1, 3), (2, 3), (3, 3)])

    def test_verify_image_failures(self):
        parts = [b"a" * 100, b"b" * 50, b"c" * 7]
        chunks = [(len(part), digest(part)) for part in parts]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = b"".join(parts)
            bad_hash = root / "hash.dmg"
            bad_hash.write_bytes(good[:120] + b"X" + good[121:])
            with self.assertRaises(RecoveryError) as ctx:
                verify_image(bad_hash, chunks)
            self.assertIn("integrity check (chunk 2 of 3)", ctx.exception.message)

            short = root / "short.dmg"
            short.write_bytes(good[:120])
            with self.assertRaises(RecoveryError) as ctx:
                verify_image(short, chunks)
            self.assertIn("incomplete (chunk 2 of 3)", ctx.exception.message)

            long = root / "long.dmg"
            long.write_bytes(good + b"!")
            with self.assertRaises(RecoveryError) as ctx:
                verify_image(long, chunks)
            self.assertIn("larger", ctx.exception.message.lower())

            event = threading.Event()
            event.set()
            with self.assertRaises(RecoveryError) as ctx:
                verify_image(root / "hash.dmg", chunks, cancel_event=event)
            self.assertIn("canceled", ctx.exception.message.lower())

            missing = root / "missing.dmg"
            with self.assertRaises(FileNotFoundError):
                verify_image(missing, chunks)


class DownloadAssetTests(unittest.TestCase):
    def test_download_with_cookie_and_progress(self):
        body = bytes(range(256)) * 800
        request_holder = []

        def route(request):
            request_holder.append(request)
            return FakeResponse(body, headers={"Content-Length": str(len(body))}, max_read=30_000)

        opener = FakeOpener(route)
        progress = []
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "BaseSystem.dmg"
            _download_asset(
                "https://cdn.example.test/path/BaseSystem.dmg",
                "asset-token-1",
                destination,
                opener=opener,
                progress=lambda done, total: progress.append((done, total)),
            )
            self.assertEqual(destination.read_bytes(), body)
            self.assertFalse(destination.with_name(destination.name + ".part").exists())
            self.assertEqual(progress[-1], (len(body), len(body)))
            self.assertTrue(all(done <= total for done, total in progress))
            headers = header_dict(request_holder[0])
            self.assertEqual(headers["host"], "cdn.example.test")
            self.assertEqual(headers["cookie"], "AssetToken=asset-token-1")
            self.assertEqual(headers["user-agent"], "InternetRecovery/1.0")

    def test_download_failures_clean_up_partial_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            destination = root / "file.bin"

            with self.assertRaises(RecoveryError) as ctx:
                _download_asset("https://cdn.example.test/a", "t", destination, opener=FakeOpener(lambda r: FakeResponse(b"abc", headers={"Content-Length": "10"})))
            self.assertIn("ended early", ctx.exception.message)
            self.assertFalse(destination.exists())
            self.assertEqual([path.name for path in root.iterdir()], [])

            with self.assertRaises(RecoveryError) as ctx:
                _download_asset("https://cdn.example.test/a", "t", destination, opener=FakeOpener(lambda r: FakeResponse(b"abc")), min_bytes=10)
            self.assertIn("too small", ctx.exception.message)
            self.assertEqual([path.name for path in root.iterdir()], [])

            def not_found(request):
                return urllib.error.HTTPError(request.full_url, 404, "missing", {}, None)

            with self.assertRaises(RecoveryError) as ctx:
                _download_asset("https://cdn.example.test/a", "t", destination, opener=FakeOpener(not_found))
            self.assertIn("404", ctx.exception.message)

            with self.assertRaises(RecoveryError) as ctx:
                _download_asset("ftp://cdn.example.test/a", "t", destination)
            self.assertIn("invalid download link", ctx.exception.message.lower())

            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(RecoveryError) as ctx:
                _download_asset("https://cdn.example.test/a", "t", destination, opener=FakeOpener(lambda r: FakeResponse(b"abcdef" * 1000)), cancel_event=cancel)
            self.assertIn("canceled", ctx.exception.message.lower())
            self.assertFalse(destination.exists())
            self.assertEqual([path.name for path in root.iterdir()], [])


class VerifiedImageDownloadTests(unittest.TestCase):
    def setUp(self):
        self.payload = bytes(range(32))
        parts = [self.payload[:10], self.payload[10:22], self.payload[22:]]
        self.chunks = [(len(part), digest(part)) for part in parts]
        self.total = len(self.payload)

    def make_router(
        self,
        body=None,
        *,
        requests,
        ignore_range=False,
        drop_after=None,
        bad_range=False,
        fail_on_request=False,
    ):
        body = self.payload if body is None else body

        def route(request):
            if fail_on_request:
                raise AssertionError("download request should not be made")
            requests.append(request)
            headers = header_dict(request)
            range_header = headers.get("range")
            if range_header and not ignore_range:
                start = int(range_header[len("bytes=") :].split("-", 1)[0])
                response_headers = {
                    "Content-Range": f"bytes {start}-{len(body) - 1}/{len(body)}",
                    "Content-Length": str(len(body) - start),
                }
                if bad_range:
                    response_headers["Content-Range"] = f"bytes 0-{len(body) - 1}/{len(body)}"
                remaining = body[start:]
                if drop_after is not None:
                    remaining = remaining[:drop_after]
                return FakeResponse(remaining, headers=response_headers, status=206, max_read=3)
            sent = body if drop_after is None else body[:drop_after]
            return FakeResponse(sent, headers={"Content-Length": str(len(body))}, status=200, max_read=3)

        return route

    def test_partial_download_keeps_and_resumes_verified_chunks(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "BaseSystem.dmg"
            part = destination.with_name(destination.name + ".part")
            first_requests = []
            first_events = []
            with self.assertRaises(RecoveryError) as ctx:
                _download_verified_image(
                    "https://cdn.example.test/BaseSystem.dmg",
                    "token",
                    destination,
                    self.chunks,
                    opener=FakeOpener(self.make_router(drop_after=15, requests=first_requests)),
                    progress=lambda done, total: first_events.append((done, total)),
                )
            self.assertIn("ended early", ctx.exception.message.lower())
            self.assertIn("kept", ctx.exception.message.lower())
            self.assertFalse(destination.exists())
            self.assertEqual(part.read_bytes(), self.payload[:10])
            self.assertEqual(first_events[0], (0, self.total))
            self.assertIn((10, self.total), first_events)
            self.assertNotIn("range", header_dict(first_requests[0]))

            second_requests = []
            second_events = []
            _download_verified_image(
                "https://cdn.example.test/BaseSystem.dmg",
                "token",
                destination,
                self.chunks,
                opener=FakeOpener(self.make_router(requests=second_requests)),
                progress=lambda done, total: second_events.append((done, total)),
            )
            self.assertEqual(destination.read_bytes(), self.payload)
            self.assertFalse(part.exists())
            self.assertEqual(header_dict(second_requests[0]).get("range"), "bytes=10-")
            self.assertEqual(second_events[0], (10, self.total))
            self.assertEqual(second_events[-1], (self.total, self.total))

    def test_complete_saved_piece_finishes_without_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "BaseSystem.dmg"
            part = destination.with_name(destination.name + ".part")
            part.write_bytes(self.payload)
            requests = []
            events = []
            _download_verified_image(
                "https://cdn.example.test/BaseSystem.dmg",
                "token",
                destination,
                self.chunks,
                opener=FakeOpener(self.make_router(requests=requests, fail_on_request=True)),
                progress=lambda done, total: events.append((done, total)),
            )
            self.assertEqual(requests, [])
            self.assertEqual(destination.read_bytes(), self.payload)
            self.assertFalse(part.exists())
            self.assertEqual(events, [(self.total, self.total)])

    def test_server_ignoring_range_still_uses_saved_pieces(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "BaseSystem.dmg"
            part = destination.with_name(destination.name + ".part")
            part.write_bytes(self.payload[:10])
            requests = []
            events = []
            _download_verified_image(
                "https://cdn.example.test/BaseSystem.dmg",
                "token",
                destination,
                self.chunks,
                opener=FakeOpener(self.make_router(requests=requests, ignore_range=True)),
                progress=lambda done, total: events.append((done, total)),
            )
            self.assertEqual(header_dict(requests[0]).get("range"), "bytes=10-")
            self.assertEqual(destination.read_bytes(), self.payload)
            self.assertFalse(part.exists())
            self.assertEqual(events[0], (10, self.total))

    def test_verified_prefix_trims_partial_and_bad_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            part = Path(tmp) / "BaseSystem.dmg.part"
            part.write_bytes(self.payload[:22] + b"bad")
            self.assertEqual(_verified_part_prefix(part, self.chunks), (22, 2))
            self.assertEqual(part.read_bytes(), self.payload[:22])

            part.write_bytes(self.payload[:10] + b"X" + self.payload[11:])
            self.assertEqual(_verified_part_prefix(part, self.chunks), (10, 1))
            self.assertEqual(part.read_bytes(), self.payload[:10])

            part.write_bytes(b"X" + self.payload[1:])
            self.assertEqual(_verified_part_prefix(part, self.chunks), (0, 0))
            self.assertEqual(part.read_bytes(), b"")

            part.unlink()
            self.assertEqual(_verified_part_prefix(part, self.chunks), (0, 0))

    def test_cancel_keeps_verified_chunks(self):
        cancel = threading.Event()
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "BaseSystem.dmg"
            part = destination.with_name(destination.name + ".part")
            requests = []

            def on_progress(done, total):
                if done >= 10:
                    cancel.set()

            with self.assertRaises(RecoveryError) as ctx:
                _download_verified_image(
                    "https://cdn.example.test/BaseSystem.dmg",
                    "token",
                    destination,
                    self.chunks,
                    opener=FakeOpener(self.make_router(requests=requests)),
                    progress=on_progress,
                    cancel_event=cancel,
                )
            self.assertIn("canceled", ctx.exception.message.lower())
            self.assertFalse(destination.exists())
            self.assertEqual(part.read_bytes(), self.payload[:10])

    def test_cancel_before_prefix_check_keeps_existing_part(self):
        cancel = threading.Event()
        cancel.set()
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "BaseSystem.dmg"
            part = destination.with_name(destination.name + ".part")
            part.write_bytes(self.payload)
            requests = []
            with self.assertRaises(RecoveryError) as ctx:
                _download_verified_image(
                    "https://cdn.example.test/BaseSystem.dmg",
                    "token",
                    destination,
                    self.chunks,
                    opener=FakeOpener(self.make_router(requests=requests, fail_on_request=True)),
                    cancel_event=cancel,
                )
            self.assertIn("canceled", ctx.exception.message.lower())
            self.assertEqual(requests, [])
            self.assertEqual(part.read_bytes(), self.payload)
            self.assertFalse(destination.exists())

    def test_bad_chunk_keeps_earlier_verified_chunks(self):
        bad = bytearray(self.payload)
        bad[12] ^= 0xFF
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "BaseSystem.dmg"
            part = destination.with_name(destination.name + ".part")
            requests = []
            with self.assertRaises(RecoveryError) as ctx:
                _download_verified_image(
                    "https://cdn.example.test/BaseSystem.dmg",
                    "token",
                    destination,
                    self.chunks,
                    opener=FakeOpener(self.make_router(bytes(bad), requests=requests)),
                )
            self.assertIn("integrity check (chunk 2 of 3)", ctx.exception.message)
            self.assertIn("verified part was kept", ctx.exception.message)
            self.assertFalse(destination.exists())
            self.assertEqual(part.read_bytes(), self.payload[:10])

    def test_unexpected_partial_range_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "BaseSystem.dmg"
            part = destination.with_name(destination.name + ".part")
            part.write_bytes(self.payload[:10])
            requests = []
            with self.assertRaises(RecoveryError) as ctx:
                _download_verified_image(
                    "https://cdn.example.test/BaseSystem.dmg",
                    "token",
                    destination,
                    self.chunks,
                    opener=FakeOpener(self.make_router(requests=requests, bad_range=True)),
                )
            self.assertIn("range", ctx.exception.message.lower())
            self.assertFalse(destination.exists())
            self.assertEqual(part.read_bytes(), self.payload[:10])

    def test_content_range_requires_expected_total_and_valid_end(self):
        self.assertEqual(_content_range_start("bytes 10-31/32", 32), 10)
        self.assertEqual(_content_range_start("bytes 0-0/*"), 0)
        self.assertIsNone(_content_range_start("bytes 10-31/33", 32))
        self.assertIsNone(_content_range_start("bytes 10-31/32", 31))
        self.assertIsNone(_content_range_start("bytes 10-40/32", 32))
        self.assertIsNone(_content_range_start("bytes 31-10/32", 32))

    def test_unsatisfiable_range_discards_part_and_retries_without_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "BaseSystem.dmg"
            part = destination.with_name(destination.name + ".part")
            part.write_bytes(self.payload[:10])
            seen_ranges = []
            events = []

            def route(request):
                headers = header_dict(request)
                seen_ranges.append(headers.get("range"))
                if headers.get("range"):
                    return urllib.error.HTTPError(request.full_url, 416, "range not satisfiable", {}, None)
                return FakeResponse(self.payload, headers={"Content-Length": str(self.total)}, max_read=3)

            _download_verified_image(
                "https://cdn.example.test/BaseSystem.dmg",
                "token",
                destination,
                self.chunks,
                opener=FakeOpener(route),
                progress=lambda done, total: events.append((done, total)),
            )
            self.assertEqual(seen_ranges, ["bytes=10-", None])
            self.assertEqual(destination.read_bytes(), self.payload)
            self.assertFalse(part.exists())
            self.assertEqual(events[0], (10, self.total))
            self.assertIn((0, self.total), events)
            self.assertEqual(events[-1], (self.total, self.total))

    def test_repeated_416_fails_without_looping(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "BaseSystem.dmg"
            part = destination.with_name(destination.name + ".part")
            part.write_bytes(self.payload[:10])
            seen_ranges = []

            def route(request):
                seen_ranges.append(header_dict(request).get("range"))
                return FakeResponse(b"", status=416)

            with self.assertRaises(RecoveryError) as ctx:
                _download_verified_image(
                    "https://cdn.example.test/BaseSystem.dmg",
                    "token",
                    destination,
                    self.chunks,
                    opener=FakeOpener(route),
                )
            self.assertIn("HTTP 416", ctx.exception.message)
            self.assertEqual(seen_ranges, ["bytes=10-", None])
            self.assertFalse(part.exists())
            self.assertFalse(destination.exists())

    def test_connection_reset_keeps_verified_chunks_with_clear_message(self):
        payload = self.payload
        total = self.total
        responses = []

        class ResettingResponse:
            status = 200
            headers = {"Content-Length": str(total)}

            def __init__(self):
                self.sent = False
                self.closed = False

            def read(self, amount=-1):
                if not self.sent:
                    self.sent = True
                    return payload[:12]
                raise ConnectionResetError(104, "connection reset by peer")

            def close(self):
                self.closed = True

        def route(request):
            response = ResettingResponse()
            responses.append(response)
            return response

        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "BaseSystem.dmg"
            part = destination.with_name(destination.name + ".part")
            with self.assertRaises(RecoveryError) as ctx:
                _download_verified_image(
                    "https://cdn.example.test/BaseSystem.dmg",
                    "token",
                    destination,
                    self.chunks,
                    opener=FakeOpener(route),
                )
            message = ctx.exception.message
            self.assertIn("kept 10 of 32 verified bytes", message)
            self.assertIn("Prepare macOS VM", message)
            self.assertFalse(destination.exists())
            self.assertEqual(part.read_bytes(), payload[:10])
            self.assertTrue(responses[0].closed)


class FetchRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload = b"0123456789abcdef" * (1024 * 1024 + 1)  # slightly over 16 MiB
        sizes = [5 * 1024 * 1024, 7 * 1024 * 1024]
        sizes.append(len(cls.payload) - sum(sizes))
        cls.chunks = []
        position = 0
        for size in sizes:
            part = cls.payload[position : position + size]
            cls.chunks.append((size, digest(part)))
            position += size
        cls.chunklist = build_chunklist(cls.chunks)

    def make_opener(self, image_body=None, image_hash=None, observed=None, image_limit=None):
        image_body = self.payload if image_body is None else image_body
        image_hash = hashlib.sha256(image_body).hexdigest() if image_hash is None else image_hash
        info = INFO_TEXT.replace("AH: " + "ab" * 32, "AH: " + image_hash)

        def route(request):
            url = request.full_url
            headers = header_dict(request)
            if observed is not None:
                observed.append((request.get_method(), url, headers))
            if url == "http://osrecovery.apple.com/":
                return FakeResponse(b"", headers={"Set-Cookie": "session=sess-1; path=/"})
            if url.endswith("/InstallationPayload/RecoveryImage"):
                return FakeResponse(info.encode("ascii"))
            if url.endswith("BaseSystem.chunklist"):
                return FakeResponse(self.chunklist, headers={"Content-Length": str(len(self.chunklist))})
            if url.endswith("BaseSystem.dmg"):
                range_header = headers.get("range") or ""
                start = 0
                status = 200
                response_headers = {"Content-Length": str(len(image_body))}
                if range_header.startswith("bytes="):
                    start = int(range_header[len("bytes=") :].split("-", 1)[0])
                    status = 206
                    response_headers = {
                        "Content-Range": f"bytes {start}-{len(image_body) - 1}/{len(image_body)}",
                        "Content-Length": str(len(image_body) - start),
                    }
                body = image_body[start:]
                if image_limit is not None:
                    body = body[:image_limit]
                return FakeResponse(body, headers=response_headers, status=status, max_read=2 * 1024 * 1024)
            raise AssertionError("unexpected URL " + url)

        return FakeOpener(route)

    def test_fetch_recovery_image_success(self):
        observed = []
        opener = self.make_opener(observed=observed)
        events = []
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "vm" / "BaseSystem.dmg"
            with mock.patch.object(macrecovery, "verify_chunklist", return_value=self.chunks) as verify:
                result = fetch_recovery_image(
                    destination,
                    "Mac-827FAC58A8FDFA22",
                    "00000000000000000",
                    "default",
                    opener=opener,
                    progress=lambda stage, done, total: events.append((stage, done, total)),
                    timeout=5,
                )
            verify.assert_called_once_with(destination.with_suffix(".chunklist"))
            self.assertEqual(result["product"], "696-08090")
            self.assertEqual(result["bytes"], len(self.payload))
            self.assertEqual(result["sha256"], hashlib.sha256(self.payload).hexdigest())
            self.assertEqual(result["dmg"], str(destination))
            self.assertEqual(destination.read_bytes(), self.payload)
            self.assertTrue(destination.with_suffix(".chunklist").is_file())
            self.assertEqual([name for name in Path(destination.parent).iterdir() if name.name.endswith(".part")], [])
            self.assertEqual(events[0], ("chunklist", 0, 0))
            self.assertIn(("image", 0, len(self.payload)), events)
            self.assertEqual(events[-1][0], "image")
            self.assertEqual(events[-1][1], len(self.payload))
            # Download requests carry the asset tokens returned by Apple.
            urls = [(method, url, headers.get("cookie")) for method, url, headers in observed]
            self.assertEqual(urls[0][0], "GET")
            self.assertEqual(urls[1][0], "POST")
            self.assertIn(("GET", "https://oscdn.apple.com/content/downloads/test/BaseSystem.chunklist", "AssetToken=token-chunk"), urls)
            self.assertIn(("GET", "https://oscdn.apple.com/content/downloads/test/BaseSystem.dmg", "AssetToken=token-image"), urls)

    def test_fetch_recovery_image_resumes_verified_chunks_after_drop(self):
        prefix = sum(size for size, _digest in self.chunks[:2])
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "BaseSystem.dmg"
            part = destination.with_name(destination.name + ".part")
            first = self.make_opener(image_limit=prefix)
            with mock.patch.object(macrecovery, "verify_chunklist", return_value=self.chunks):
                with self.assertRaises(RecoveryError) as ctx:
                    fetch_recovery_image(destination, "Mac-827FAC58A8FDFA22", opener=first, timeout=5)
            self.assertIn("ended early", ctx.exception.message.lower())
            self.assertFalse(destination.exists())
            self.assertFalse(destination.with_suffix(".chunklist").exists())
            self.assertEqual(part.read_bytes(), self.payload[:prefix])

            observed = []
            second = self.make_opener(observed=observed)
            events = []
            with mock.patch.object(macrecovery, "verify_chunklist", return_value=self.chunks):
                result = fetch_recovery_image(
                    destination,
                    "Mac-827FAC58A8FDFA22",
                    opener=second,
                    progress=lambda stage, done, total: events.append((stage, done, total)),
                    timeout=5,
                )
            self.assertEqual(result["bytes"], len(self.payload))
            self.assertEqual(destination.read_bytes(), self.payload)
            self.assertFalse(part.exists())
            image_headers = [headers for _method, url, headers in observed if url.endswith("BaseSystem.dmg")]
            self.assertEqual(image_headers[-1].get("range"), f"bytes={prefix}-")
            self.assertIn(("image", prefix, len(self.payload)), events)

    def test_fetch_recovery_image_bad_chunk_digest(self):
        opener = self.make_opener()
        bad_chunks = list(self.chunks)
        last_size, _last_digest = bad_chunks[-1]
        bad_chunks[-1] = (last_size, b"\x00" * 32)
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "BaseSystem.dmg"
            with mock.patch.object(macrecovery, "verify_chunklist", return_value=bad_chunks):
                with self.assertRaises(RecoveryError) as ctx:
                    fetch_recovery_image(destination, "Mac-827FAC58A8FDFA22", opener=opener, timeout=5)
            self.assertIn("integrity check", ctx.exception.message)
            self.assertFalse(destination.exists())
            self.assertFalse(destination.with_suffix(".chunklist").exists())
            part = destination.with_name(destination.name + ".part")
            self.assertTrue(part.is_file())
            verified = sum(size for size, _digest in self.chunks[:2])
            self.assertEqual(part.read_bytes(), self.payload[:verified])

    def test_fetch_recovery_image_bad_server_answer(self):
        def route(request):
            return FakeResponse(b"AP: broken\n")

        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "BaseSystem.dmg"
            with self.assertRaises(RecoveryError):
                fetch_recovery_image(destination, "Mac-827FAC58A8FDFA22", opener=FakeOpener(route), timeout=5)
            self.assertFalse(destination.exists())
            self.assertEqual(list(Path(tmp).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
