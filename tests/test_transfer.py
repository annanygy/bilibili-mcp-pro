"""Exercise the Python DASH adapter with in-memory HTTP replies and local files."""
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from io import BytesIO, StringIO
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Barrier, Event
import unittest
from unittest.mock import Mock, patch

from bilibili_mcp_pro import transfer as t, worker as w

BV = "BV0000000001"
V = "https://v.bilivideo.com/track?signature=synthetic-leak-marker"
MIRROR = "https://m.bilivideo.cn:443/track"
A = "https://a.bilivideo.cn/audio"
BODY = b"abcdefghijklmnopqr"


def response(data=b"", status=200, content_range=None, etag=None):
    r = BytesIO(data)
    r.status = status
    r.chunked = False
    r.headers = Message()
    r.headers["Content-Type"] = "video/mp4"
    r.headers["Content-Length"] = str(len(data))
    if content_range:
        r.headers["Content-Range"] = content_range
    if etag:
        r.headers["ETag"] = etag
    return r


def part(start, end, body=BODY, etag='"v1"'):
    end = min(end, len(body) - 1)
    return response(body[start:end + 1], 206, f"bytes {start}-{end}/{len(body)}", etag)


class TransferTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        sizes = patch.multiple(t, CHUNK=4, BLOCK=2)
        sizes.start()
        self.addCleanup(sizes.stop)
        self.calls = []
        self.enterContext(patch.object(t, "guard", Mock(generation=0)))
        transport = patch.object(t.http.client, "HTTPSConnection", side_effect=self.connection)
        transport.start()
        self.addCleanup(transport.stop)

    def connection(self, host, **kwargs):
        def request(method, path, headers):
            self.assertEqual(method, "GET")
            self.assertEqual(headers["Referer"], f"https://www.bilibili.com/video/{BV}")
            self.assertFalse(set(headers) - {"User-Agent", "Referer", "Range", "If-Range"})
            lo, hi = map(int, headers["Range"].removeprefix("bytes=").split("-"))
            self.calls.append((host, lo, hi, headers.get("If-Range")))
            conn.getresponse.side_effect = lambda: self.respond(host, lo, hi)

        conn = Mock()
        conn.request.side_effect = request
        return conn

    def test_stdin_and_endpoint_boundaries(self):
        for video, audio in (([V, MIRROR], [A]), ([V], []), ([], [A, MIRROR])):
            payload = "\n".join([*video, "", *audio]) + "\n"
            self.assertEqual(t.read_tracks(payload), (video, audio))
        for invalid in (V + "\n" + A + "\n", V + "\n\n\n" + A + "\n"):
            with self.assertRaises(t.Failure):
                t.read_tracks(invalid)
        for url in ("http://v.bilivideo.com/a", V + "#bad", V + "\n", "https://x.bilivideo.com.evil/a",
                    "https://x.bilivideo.com:80/a", "https://user@x.bilivideo.com/a", "file:///tmp/a"):
            with self.subTest(url=url), self.assertRaises(t.Failure):
                t.endpoint(url)
        for mode, video, audio in (("audio", [V], [A]), ("video", [V], [A]), ("av", [], [A])):
            with self.assertRaises(t.Failure):
                t.run(BV, "80", mode, video, audio)
        self.assertFalse(self.calls)

    def test_range_headers_and_response_boundaries(self):
        for key, value in (("Content-Length", "4"), ("Content-Range", "bytes 0-3/18"),
                           ("ETag", '"other"'), ("Transfer-Encoding", "chunked"),
                           ("Content-Encoding", "gzip")):
            r = part(0, 3)
            r.headers[key] = value
            with self.subTest(key=key), self.assertRaises(t.InvalidResponse):
                t.validate(r, 0, 3, None)
        for r in (response(b"text", 206), response(b"text", 206, "bytes 1-4/5"),
                  response(b"text", 206, "bytes 0-2/5"), response(b"text", 206, "bytes 0-3/*"),
                  response(b"text", 206, "bytes 0-3/2"), response(b"text", 200, "bytes 0-3/4"),
                  response(b""), response(status=404)):
            with self.assertRaises(t.InvalidResponse):
                t.validate(r, 0, 3, None)
        for mime in ("text/html", "application/json"):
            r = part(0, 3)
            r.headers.replace_header("Content-Type", mime)
            with self.assertRaises(t.InvalidResponse):
                t.validate(r, 0, 3, None)
        with self.assertRaises(t.InvalidResponse):
            t.validate(response(b"full"), 4, 7, None)

    def test_entity_mismatch_is_not_stitched(self):
        for before, after in (('"a"', '"b"'), ('"a"', None), ('W/"a"', 'W/"b"')):
            identity, _ = t.validate(part(0, 3, etag=before), 0, 3, None)
            with self.subTest(before=before), self.assertRaises(t.InvalidResponse):
                t.validate(part(4, 7, etag=after), 4, 7, identity)
        first, second = part(0, 3, etag=None), part(4, 7, etag=None)
        first.headers["Last-Modified"] = "Mon, 14 Dec 2026 12:00:00 GMT"
        second.headers["Last-Modified"] = "Tue, 15 Dec 2026 12:00:00 GMT"
        with self.assertRaises(t.InvalidResponse):
            t.validate(second, 4, 7, t.validate(first, 0, 3, None)[0])
        with self.assertRaises(t.InvalidResponse):
            t.validate(part(4, 7, BODY + b"x"), 4, 7, t.validate(part(0, 3), 0, 3, None)[0])

    def test_rolling_ranges_fill_free_lane_and_write_short_tail(self):
        ready = Barrier(3, timeout=4)
        tail_started = Event()

        def respond(host, lo, hi):
            if lo in (4, 8, 12):
                ready.wait()
            if lo in (4, 8):
                self.assertTrue(tail_started.wait(timeout=3), "free lane never started the tail")
            if lo == 16:
                tail_started.set()
            return part(lo, hi)

        self.respond = respond
        self.assertEqual(t.track(None, [V], BV, "v", False), len(BODY))
        self.assertEqual(Path("v").read_bytes(), BODY)
        self.assertEqual(sorted(self.calls), [
            ("v.bilivideo.com", i, min(i + 3, len(BODY) - 1), '"v1"' if i else None)
            for i in range(0, len(BODY), 4)])

    def test_retry_replaces_short_body_without_overwriting_neighbors(self):
        def respond(host, lo, hi):
            if host.startswith("v.") and lo == 4:
                r = part(lo, hi)
                r.write(b"XX")
                r.truncate()
                r.seek(0)
                return r
            return part(lo, hi)

        self.respond = respond
        t.track(None, [V, MIRROR], BV, "v", False)
        self.assertEqual(Path("v").read_bytes(), BODY)
        self.assertEqual([c[0] for c in self.calls if c[1] == 4], ["v.bilivideo.com", "m.bilivideo.cn"])

    def test_retry_first_response_discards_old_tail(self):
        first = response(b"unusable")
        first.headers.replace_header("Content-Length", "12")
        self.respond = Mock(side_effect=[first, response(b"abc")])
        self.assertEqual(t.track(None, [V, MIRROR], BV, "v", False), 3)
        self.assertEqual(Path("v").read_bytes(), b"abc")

    def test_weak_tag_pins_source_and_no_if_range(self):
        self.respond = Mock(side_effect=[response(status=302), part(0, 3, b"abcde", 'W/"a"'),
                                         TimeoutError(), part(4, 4, b"abcde", 'W/"a"')])
        t.track(None, [V, MIRROR], BV, "v", False)
        self.assertEqual(Path("v").read_bytes(), b"abcde")
        self.assertEqual(self.calls, [("v.bilivideo.com", 0, 3, None),
                                      ("m.bilivideo.cn", 0, 3, None),
                                      ("m.bilivideo.cn", 4, 4, None),
                                      ("m.bilivideo.cn", 4, 4, None)])

    def test_weak_mirror_fallback_restarts_from_zero(self):
        self.respond = Mock(side_effect=[part(0, 3, b"first", None), TimeoutError(), TimeoutError(),
                                         part(0, 3, b"other", None), part(4, 4, b"other", None)])
        t.track(None, [V, MIRROR], BV, "v", False)
        self.assertEqual(Path("v").read_bytes(), b"other")
        self.assertEqual([c[1] for c in self.calls], [0, 4, 4, 0, 4])

    def test_no_retry_for_denials_and_bounded_retries(self):
        for status, code, attempts in [(302, 11, 4), (503, 13, 4), (401, 13, 1), (403, 13, 1),
                                       (412, 13, 1), (429, 13, 1)]:
            self.calls.clear()
            self.respond = lambda *args: response(b"synthetic-leak-marker", status)
            with self.subTest(status=status), self.assertRaises(t.Failure) as err:
                t.track(None, [V, MIRROR], BV, str(status), False)
            self.assertEqual(err.exception.args, (code,))
            self.assertEqual(len(self.calls), attempts)

    def test_no_extra_bytes_or_short_writes(self):
        with open("track", "xb") as stream:
            with self.assertRaises(t.InvalidResponse):
                t.write_range(stream.fileno(), response(b"extra"), 0, 4)
            with patch.object(t.os, "pwrite", return_value=1), self.assertRaises(t.Failure) as err:
                t.write_range(stream.fileno(), response(b"data"), 0, 4)
            self.assertEqual(err.exception.args, (31,))

    def test_ffmpeg_track_selection_and_parallel_tracks(self):
        for mode, inputs, streams, output in [
                ("av", ["video.m4s", "audio.m4s"], ["0:V:0", "1:a:0"], "video.mp4"),
                ("audio", ["audio.m4s"], ["0:a:0"], "audio.m4a"),
                ("video", ["video.m4s"], ["0:V:0"], "video.mp4")]:
            ready = Barrier(len(inputs), timeout=4)

            def respond(*args):
                ready.wait()
                return response(BODY)

            def mux(cmd, **kwargs):
                def values(opt):
                    return [cmd[i+1] for i, v in enumerate(cmd) if v == opt]
                self.assertNotIn("synthetic-leak-marker", str(cmd))
                self.assertEqual(values("-protocol_whitelist"), ["file"] * len(inputs))
                self.assertEqual(values("-i"), inputs)
                self.assertEqual(values("-map"), streams)
                self.assertEqual(values("-c"), ["copy"])
                self.assertEqual(values("-strict"), ["unofficial"])
                self.assertEqual(Path(cmd[-1]).name, output)
                self.assertIn("-n", cmd)
                self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
                Path(cmd[-1]).write_bytes(b"muxed")
                return Mock(returncode=0)

            self.respond = respond
            with self.subTest(mode=mode), patch.object(t.subprocess, "run", side_effect=mux) as ffmpeg:
                t.run(BV, "126", mode, [V] if mode != "audio" else [], [A] if mode != "video" else [])
                ffmpeg.assert_called_once()
                for name in inputs + [output]:
                    Path(name).unlink()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_real_remux_rejects_unrequested_tracks(self):
        # Both mocked sources contain both streams. Verify selection on the
        # resulting files, including containers whose extension is .m4a.
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "color=s=32x32:r=2:d=1",
                        "-f", "lavfi", "-i", "sine=duration=1", "-c:v", "mpeg4", "-c:a", "aac",
                        "-f", "mp4", "input.mp4"], check=True, timeout=15)
        body = Path("input.mp4").read_bytes()
        self.respond = lambda *args: response(body)
        local_run = subprocess.run

        def mux(cmd, **kw):
            return local_run([shutil.which("ffmpeg"), *cmd[1:]], timeout=15, **kw)

        for mode, expected in [("audio", ["aac"]), ("video", ["mpeg4"]), ("av", ["mpeg4", "aac"])]:
            with self.subTest(mode=mode), patch.object(t.subprocess, "run", side_effect=mux), \
                    patch.object(t, "BLOCK", 4096):
                t.run(BV, "80", mode, [V] if mode != "audio" else [], [A] if mode != "video" else [])
            out = "audio.m4a" if mode == "audio" else "video.mp4"
            codecs = subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", out],
                text=True, timeout=15)
            self.assertEqual(codecs.splitlines(), expected)
            for name in ("video.m4s", "audio.m4s", out):
                Path(name).unlink(missing_ok=True)

    def test_failed_adapter_does_not_publish_or_expose_streams(self):
        # Run the worker-to-adapter pipe in process with fake network and mux.
        def mux(cmd, **kwargs):
            self.assertNotIn("synthetic-leak-marker", str(cmd))
            Path(cmd[-1]).write_bytes(b"partial")
            return Mock(returncode=1)

        def adapter(cmd, **kwargs):
            self.assertNotIn("synthetic-leak-marker", str(cmd))
            self.assertEqual(cmd[-6], "bilibili_mcp_pro.transfer")
            previous = os.getcwd()
            try:
                os.chdir(kwargs["cwd"])
                output = StringIO()
                with patch.object(sys, "argv", cmd[-6:]), patch.object(sys, "stdin", StringIO(kwargs["input"].decode())), \
                        patch.object(t, "AccountGuard", return_value=t.guard), patch.object(t.os, "umask"), \
                        redirect_stdout(output), redirect_stderr(output), self.assertRaises(SystemExit) as code:
                    t.main()
                self.assertEqual(output.getvalue(), "")
                return Mock(returncode=code.exception.code)
            finally:
                os.chdir(previous)

        folder = Path("task").resolve()
        folder.mkdir()
        for status, reason in [(503, "视频轨"), (200, "FFmpeg")]:
            self.respond = lambda *args: response(BODY, status)
            with patch.object(w, "run_adapter", side_effect=adapter), patch.object(w, "guard", t.guard), \
                    patch.object(t.subprocess, "run", side_effect=mux), patch.object(w, "inspect_video") as inspect:
                with self.assertRaisesRegex(w.Problem, reason) as err:
                    w.download(folder, dict(bvid=BV, part=1, duration_seconds=1), (80, [V], [A], "h264"))
                self.assertNotIn("synthetic-leak-marker", str(err.exception))
                self.assertEqual(list(folder.iterdir()), [])
                inspect.assert_not_called()

    def test_untrusted_track_prevents_both_requests(self):
        for url in ("https://a..bilivideo.com/x", "https://[", "https://v.bilivideo.com/测试",
                    "https://v.bilivideo.com/\x7f", "https://a.bilivideo.cn/\\x"):
            with self.subTest(url=url), self.assertRaises(t.Failure):
                t.run(BV, "80", "av", [V], [url])
        for bv, mode, video, audio in [(BV + "\n", "video", [V], []), (BV, "av", [V], []),
                                       (BV, "video", [], []), (BV, "audio", [], []), (BV, "none", [], [A])]:
            with self.assertRaises(t.Failure):
                t.run(bv, "80", mode, video, audio)
        self.assertFalse(self.calls)

    def test_audio_fallback_does_not_restart_video(self):
        self.respond = Mock(side_effect=[response(b"video"), response(status=302), response(status=302),
                                         part(0, 3, b"audio"), part(4, 4, b"audio")])
        t.track(None, [V], BV, "video", False)
        t.track(None, [V, MIRROR, A], BV, "audio", True)
        self.assertEqual(Path("video").read_bytes(), b"video")
        self.assertEqual(Path("audio").read_bytes(), b"audio")
        self.assertEqual([host.split(".")[0] for host, *_ in self.calls], list("vvmaa"))

    def test_duplicate_mirrors_are_not_retried_independently(self):
        self.respond = Mock(side_effect=OSError("synthetic-leak-marker"))
        with self.assertRaises(t.Failure) as err:
            t.track(None, [V, V], BV, "clip", False)
        self.assertEqual(err.exception.args, (10,))
        self.assertEqual(len(self.calls), 2)

    def test_no_overwrite_even_during_mux(self):
        target = Path("video.mp4")
        target.symlink_to("missing")
        with self.assertRaises(t.Failure) as err:
            t.run(BV, "80", "video", [V], [])
        self.assertEqual(err.exception.args, (31,))
        self.assertTrue(target.is_symlink())
        self.assertFalse(self.calls)
        target.unlink()

        def mux(cmd, **kwargs):
            target.write_bytes(b"existing")
            Path(cmd[-1]).write_bytes(b"new")
            return Mock(returncode=0)

        self.respond = lambda *args: response(BODY)
        with patch.object(t.subprocess, "run", side_effect=mux), self.assertRaises(t.Failure) as err:
            t.run(BV, "80", "video", [V], [])
        self.assertEqual(err.exception.args, (31,))
        self.assertEqual(target.read_bytes(), b"existing")
        self.assertFalse(list(Path.cwd().glob(".mux-*")))

    def test_write_error_never_leaks_exception_to_parent(self):
        self.respond = lambda *args: response(BODY)
        with patch.object(t.os, "pwrite", side_effect=OSError("synthetic-leak-marker")), self.assertRaises(t.Failure) as err:
            t.track(None, [V], BV, "clip", False)
        self.assertEqual(err.exception.args, (31,))
        self.assertEqual(len(self.calls), 1)
