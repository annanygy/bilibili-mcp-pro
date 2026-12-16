"""Offline guard integration with the DASH subprocess, ranges and fallback."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import sys
from subprocess import run as run_process
import tempfile
from threading import Barrier, Event
import unittest
from unittest.mock import Mock, call, patch

from bilibili_mcp_pro.worker import AccountGuard, GuardStop
from bilibili_mcp_pro import transfer as t
from test_transfer import A, BV, MIRROR, V, part, response


class GuardedTransfer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        self.guard = Mock()
        self.stop = Event()
        self.enterContext(patch.object(t.os, "umask"))

        def check():
            if self.stop.is_set():
                raise t.GuardStop("private")

        def status(code, retry_after):
            if code in (401, 403, 412, 429):
                self.stop.set()
            check()

        self.guard.check.side_effect = check
        self.guard.before_request.side_effect = lambda *, media: check()
        self.guard.check_http.side_effect = status
        self.conn = self.enterContext(patch.object(t.http.client, "HTTPSConnection"))
        self.enterContext(patch.object(t, "guard", self.guard))
        self.mux = self.enterContext(patch.object(t.subprocess, "run"))

    def test_each_attempt_including_retry_and_mirror_needs_a_permit(self):
        events = Mock()
        events.attach_mock(self.guard.before_request, "permit")
        self.conn.return_value.request.side_effect = lambda *a, **kw: events.sent()
        self.conn.return_value.getresponse.side_effect = [
            TimeoutError(), response(status=503), response(b"ok")]
        t.track(None, [V, MIRROR], BV, "clip", False)
        self.assertEqual(events.mock_calls, [call.permit(media=True), call.sent()] * 3)
        self.assertEqual(self.guard.check_http.call_args_list, [call(503, None), call(200, None)])
        self.assertEqual(Path("clip").read_bytes(), b"ok")

    def test_paused_before_connect(self):
        self.stop.set()
        with self.assertRaises(t.GuardStop):
            t.track(None, [V, MIRROR], BV, "clip", False)
        self.conn.assert_not_called()

    def test_bundled_guard_stops_other_worker_and_preserves_retry_after(self):
        root = Path.cwd()
        peer = AccountGuard(root)
        peer.begin({"op": "download"})
        denied = response(status=429)
        denied.headers["Retry-After"] = "3600"
        self.conn.return_value.getresponse.return_value = denied
        with patch.object(t, "ROOT", root), patch.object(sys, "argv", [t.__file__, BV, "80", "1", "video", "0"]), \
                patch.object(sys, "stdin", StringIO(f"{V}\n\n")), self.assertRaises(SystemExit) as err:
            t.main()
        self.assertEqual(err.exception.code, 32)
        self.assertEqual(self.conn.call_count, 1)
        with self.assertRaises(GuardStop):
            peer.before_request()
        report = peer.status()
        self.assertEqual(report["last_code"], 429)
        self.assertGreaterEqual(report["remaining_seconds"], 3595)
        self.assertNotIn("private", "".join(p.read_text() for p in (root / ".guard").glob("*.json")))

    def test_weak_range_denial_propagates_without_mirror_or_remux(self):
        for status in (401, 403, 412, 429):
            with self.subTest(status=status):
                self.stop.clear()
                self.conn.reset_mock()
                denied = response(status=status)
                denied.headers["Retry-After"] = "120"
                self.conn.return_value.getresponse.side_effect = [part(0, 3, etag=None), denied]
                with patch.object(t, "CHUNK", 4), self.assertRaises(t.GuardStop):
                    t.run(BV, "80", "video", [V, MIRROR], [])
                self.guard.check_http.assert_called_with(status, "120")
                self.assertEqual(self.conn.call_count, 2)
                self.mux.assert_not_called()
                Path("video.m4s").unlink()

    def test_denial_in_audio_stops_video_and_exits_without_diagnostics(self):
        # Make both tracks in flight before audio denies. The pending video
        # response gets no chance to initiate later ranges.
        ready = Barrier(2, timeout=3)

        def connect(host, **kw):
            def reply():
                ready.wait()
                if host.startswith("a."):
                    return response(status=429)
                self.assertTrue(self.stop.wait(timeout=3))
                return part(0, 3)
            conn = Mock()
            conn.getresponse.side_effect = reply
            return conn

        self.conn.side_effect = connect
        script = t.__file__
        output = StringIO()
        with patch.object(t, "AccountGuard", return_value=self.guard), \
                patch.object(sys, "argv", [script, BV, "80", "1", "av", "0"]), \
                patch.object(sys, "stdin", StringIO(f"{V}\n{MIRROR}\n\n{A}\n")), \
                redirect_stdout(output), redirect_stderr(output), self.assertRaises(SystemExit) as err:
            t.main()
        self.assertEqual(err.exception.code, 32)
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(self.conn.call_count, 2)
        self.mux.assert_not_called()

    def test_parallel_range_pause_prevents_next_wave_and_mirror_fallback(self):
        self.check_parallel_denial(8, 412, [0, 4, 8, 12])

    def test_denial_in_refilled_lane_stops_pending_ranges_and_mux(self):
        self.check_parallel_denial(16, 429, [0, 4, 8, 12, 16])

    def check_parallel_denial(self, denied, status, expected):
        ready = Barrier(3, timeout=3)
        starts = []

        def connect(host, **kw):
            self.assertEqual(host, "v.bilivideo.com")
            conn = Mock()

            def request(method, path, headers):
                start, end = map(int, headers["Range"][6:].split("-"))
                starts.append(start)
                if start in (4, 8, 12):
                    ready.wait()
                if start == denied:
                    conn.getresponse.return_value = response(status=status)
                    return
                # Only range 12 may finish early to open a slot for range 16.
                if start and not (start == 12 and denied == 16):
                    self.assertTrue(self.stop.wait(timeout=3))
                conn.getresponse.return_value = part(start, end, b"x" * 40)

            conn.request.side_effect = request
            return conn

        self.conn.side_effect = connect
        with patch.object(t, "CHUNK", 4), self.assertRaises(t.GuardStop):
            t.run(BV, "80", "video", [V, MIRROR], [])
        self.assertEqual(sorted(starts), expected)
        self.assertEqual(self.guard.before_request.call_count, len(expected))
        self.mux.assert_not_called()

    def test_external_pause_during_long_response_stops_before_remaining_blocks(self):
        body = response(b"abcdefgh")
        self.conn.return_value.getresponse.return_value = body
        self.guard.check.side_effect = t.GuardStop("paused")
        clock = Mock()
        clock.monotonic.side_effect = [0, 0.05, 0.22]
        with patch.object(t, "BLOCK", 2), patch.object(t, "time", clock), self.assertRaises(t.GuardStop):
            t.track(None, [V, MIRROR], BV, "clip", False)
        self.assertEqual(Path("clip").read_bytes(), b"ab")
        self.assertEqual(self.conn.call_count, 1)
        self.assertTrue(body.closed)

    def test_external_pause_during_local_mux_cancels_completion(self):
        self.conn.return_value.getresponse.return_value = response(b"data")

        def remux(*args, **kwargs):
            self.stop.set()
            Path(args[0][-1]).write_bytes(b"staged")
            return Mock(returncode=0)

        self.mux.side_effect = remux
        with self.assertRaises(t.GuardStop):
            t.run(BV, "80", "video", [V], [])
        self.mux.assert_called_once()

    def test_missing_generation_never_connects(self):
        with patch.object(sys, "argv", [t.__file__, BV, "80", "1", "video"]), self.assertRaises(SystemExit) as err:
            t.main()
        self.assertEqual(err.exception.code, 1)
        self.conn.assert_not_called()
        with patch.object(t, "guard", None), self.assertRaises(GuardStop):
            t.track(None, [V], BV, "clip", False)
        self.conn.assert_not_called()

    def test_stale_generation_rejected_in_real_subprocess(self):
        root = Path.cwd()
        environment = dict(PATH=os.environ["PATH"], HOME=str(root),
                           BILI_DOWNLOAD_DIR=str(root), BILI_STATE_DIR=str(root.parent / (root.name + "-state")))
        failed = run_process([sys.executable, "-IB", "-m", "bilibili_mcp_pro.transfer", BV, "80", "1", "video", "9"],
                             input=b"not-a-url\n\n", env=environment, capture_output=True, timeout=15)
        self.assertEqual((failed.returncode, failed.stdout, failed.stderr), (32, b"", b""))
        self.assertFalse(Path("video.m4s").exists())
