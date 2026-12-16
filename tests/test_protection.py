"""No network, real accounts, GUI or SSH. Exercise the installed package and real background launcher."""
import asyncio
import io
import os
import threading
from email.utils import formatdate
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.error import HTTPError

from bilibili_mcp_pro.alerts import Alerts
from bilibili_mcp_pro import worker as w
from bilibili_mcp_pro.worker import AccountGuard, GuardStop
from test_keepalive import Wire, packet
from test_worker import INFO, TASK, META


class Protection(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.a = AccountGuard(self.root)
        self.b = AccountGuard(self.root)
        self.enterContext(patch.multiple(w, ROOT=self.root, guard=self.a, REQUEST_DEADLINE=None,
                                         SESSION_FILE=self.root / "missing", _api_local=threading.local(),
                                         _api_pool=w._ApiPool()))
        self.addCleanup(w.api_close_idle)
        self.addCleanup(w.api_close)

    def test_guarded_fork_and_cooldown_generation(self):
        self.assertFalse(self.a.status()["paused"])
        self.assertFalse(self.a.path.exists())
        self.a.begin({"op": "download"})
        with self.assertRaises(GuardStop):
            self.b.check_http(412, "invalid")
        with self.assertRaises(GuardStop):
            self.a.before_request(media=True)
        now = self.b.status()
        self.assertTrue(now["paused"])
        self.assertGreaterEqual(now["remaining_seconds"], 899)
        with patch("time.time", return_value=now["until"] + 1):
            self.assertFalse(self.b.status()["paused"])
            with self.assertRaises(GuardStop):
                self.a.check()  # Old queued/in-flight work cannot resume.
            self.a.begin({"op": "login"})
            self.a.before_request()

    def test_retry_after_never_shortens_pause(self):
        target = int(time.time()) + 3600
        with self.assertRaises(GuardStop):
            self.a.check_http(429, formatdate(target, usegmt=True))
        with self.assertRaises(GuardStop):
            self.b.check_http(403, "20")
        self.assertEqual(self.a.status()["until"], target)

    def test_global_pacing_independent_processes(self):
        source = '''
import sys, time
from pathlib import Path
from bilibili_mcp_pro.worker import AccountGuard
g = AccountGuard(Path(sys.argv[1]))
g.before_request()
print(time.time())
'''
        jobs = [subprocess.Popen([sys.executable, "-IB", "-c", source, str(self.root)],
                                 stdout=subprocess.PIPE, text=True) for _ in range(4)]
        starts = sorted(float(job.communicate(timeout=8)[0]) for job in jobs)
        self.assertTrue(all(j.returncode == 0 for j in jobs))
        self.assertGreaterEqual(starts[-1] - starts[0], 3 * self.a.API_GAP - 0.04)
        self.assertTrue(all(y - x >= self.a.API_GAP - 0.04 for x, y in zip(starts, starts[1:])))
        self.a.before_request(media=True)
        self.assertGreaterEqual(time.time() - starts[-1], self.a.ANY_GAP - 0.04)

    def test_shared_read_suppression_no_plaintext_and_no_writes_deduped(self):
        query = dict(op="search", keyword="confidential", page=1)
        self.assertEqual(self.a.begin(query), 0)
        self.assertGreater(self.b.begin(dict(reversed(list(query.items())))), 0)
        self.assertEqual(self.b.begin(dict(query, page=2)), 0)
        with patch("time.time", return_value=time.time() + 4):
            self.assertEqual(self.b.begin(query), 0)
        for op in ("login", "account", "download", "article_download"):
            self.assertEqual(self.a.begin(dict(op=op)), 0)
            self.assertEqual(self.b.begin(dict(op=op)), 0)
        self.assertNotIn("confidential", (self.root / ".guard/recent.json").read_text())

    def test_corrupt_state_and_symlinks_stop_before_request(self):
        self.a.begin({"op": "login"})
        path = self.root / ".guard/pause.json"
        for data in (b"{}", b"{", b'{"code":1}', b"{}" * 5000):
            path.write_bytes(data)
            with self.assertRaises(GuardStop):
                self.a.before_request()
        path.unlink()
        path.symlink_to(self.root / "missing")
        with self.assertRaises(GuardStop):
            self.a.before_request()

    def test_http_pause_survives_new_worker_and_leaves_status_available(self):
        self.enterContext(patch.object(w, "read_session", side_effect=AssertionError))
        wire = Wire([packet(status=b"412 Precondition Failed")])
        with patch.object(w.Client, "login", return_value=w.login_result("missing")), \
                patch("http.client.HTTPSConnection.connect", lambda conn: setattr(conn, "sock", wire)):
            r = w.query(dict(op="detail", video=INFO["bvid"]), None)
        self.assertEqual(len(wire.calls), 1)
        self.assertIn("412", r["risk_alert"])
        self.assertEqual(r["protection"]["last_code"], 412)
        w.configure_guard()
        self.assertIsNot(w.guard, self.a)
        with patch.object(w.Client, "login", side_effect=AssertionError) as login:
            self.assertIn("risk_alert", w.query(dict(op="login"), None))
            self.assertIn("risk_alert", w.query(dict(op="download"), None))
            self.assertEqual(w.query(dict(op="recent", limit=1), None)["tasks"], [])
            self.assertTrue(w.query(dict(op="protection"), None)["paused"])
            login.assert_not_called()

    def test_verification_codes_and_login_failures(self):
        for data in ({"code": -101}, {"code": -352}, {"code": -412}, {"code": 429},
                     {"code": -509}, {"code": 0, "data": {"v_voucher": "sensitive"}},
                     {"code": -1, "message": "请先完成人机验证"}):
            with self.subTest(data=data), self.assertRaises(GuardStop):
                self.a.check_json(data)
        self.assertNotIn("sensitive", str(self.a.status()))
        self.assertNotIn("sensitive", (self.root / ".guard/pause.json").read_text())

    def test_nav_challenge_does_not_fall_through_to_guest(self):
        self.enterContext(patch.object(w, "read_session", return_value=Mock()))
        detail = self.enterContext(patch.object(w.Client, "detail", side_effect=AssertionError))
        self.enterContext(patch.object(w, "api_open", return_value=io.BytesIO(json.dumps({"code": -352}).encode())))
        with patch("http.cookiejar.CookieJar.set_cookie"):
            r = w.query(dict(op="detail", video=INFO["bvid"]), None)
        self.assertIn("risk_alert", r)
        self.assertEqual(r["protection"]["last_code"], -352)
        detail.assert_not_called()

    def test_urllib_and_public_landing_block_on_denial(self):
        opener = Mock()
        opener.open.side_effect = HTTPError("https://example.invalid", 429, "", {"Retry-After":"1800"}, None)
        with self.assertRaises(w.GuardStop):
            w.guarded_open(opener, object(), 9)
        self.assertGreaterEqual(self.a.status()["remaining_seconds"], 1799)
        with patch("http.client.HTTPSConnection") as conn:
            with self.assertRaises(w.GuardStop):
                w.public_landing(w.Client())
            conn.return_value.request.assert_not_called()

    def test_real_launch_queue_and_pause(self):
        # Hold the first slot so both real child processes must wait. No HTTP
        # request is possible: these are text-only articles with synthetic data.
        state = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, BILI_DOWNLOAD_DIR=str(self.root), BILI_STATE_DIR=state))
        self.a.begin(dict(op="article_download"))
        active = w.download_ticket(self.root, TASK, self.a)
        self.addCleanup(active.close)
        jobs = []
        for i in (1, 2):
            client = w.Client()
            client.api = Mock(return_value=dict(id=i, title="sample", author=dict(name="test"),
                                                content="<p>offline</p>"))
            jobs.append(w.article_job(client, f"cv{i}", False))
        self.assertEqual([job["state"] for job in jobs], ["queued", "queued"])
        self.assertEqual([w.status(job["task_id"])["queue_position"] for job in jobs], [2, 3])
        self.assertEqual(w.busy_task("cv2-text")["state"], "queued")
        with self.assertRaises(GuardStop):
            self.a.check_http(429)
        active.close()
        for job in jobs:
            task = job["task_id"]
            end = time.monotonic() + 8
            while True:
                status = w.status(task)
                if status["state"] != "queued" or time.monotonic() >= end:
                    break
                time.sleep(.02)
            self.assertEqual(status["state"], "paused")
            self.assertIn("429", status["risk_alert"])
            self.assertFalse((self.root / task / "article").exists())
            self.assertIsNone(w.download_position(self.root, task))
        self.assertEqual(len(w.recent_tasks(10)), 2)

    def test_duplicate_guards_legacy_resolution_and_queue_position(self):
        path = self.root / TASK
        path.mkdir()
        w.record(path, META, "queued")
        # A different cap must use an independent task, whether the first is
        # still queued or already completed. No real transfer in this test.
        def launch(folder, fields, fd, job):
            return dict(task_id=folder.name, existing=False, **fields)
        self.enterContext(patch.object(w, "launch", launch))
        client = Mock()
        client.select.return_value = ("fresh", dict(quality_id=64, tier=720))
        def separate():
            task = w.submit(client, INFO, 720)
            self.assertFalse(task["existing"])
            self.assertEqual(task["task_id"], TASK + "-cap-720")
            self.assertEqual(task["requested_height"], 720)
        with w.directory_lock(path) as fd:
            self.assertTrue(w.acquire_writer(fd))
            separate()
        w.media_file(path).write_bytes(b"abc")
        w.record(path, META, "completed", bytes=3, seconds=1, width=1920, height=1080, audio=True)
        separate()
        self.assertEqual(w.media_file(path).read_bytes(), b"abc")
        self.assertTrue(w.submit(Mock(), INFO, 1080)["existing"])
        w.record(path, dict(META, requested_height=720), "completed",
                     bytes=3, seconds=1, width=1280, height=720, audio=True)
        self.assertTrue(w.submit(Mock(), INFO, 720)["existing"])
        other = w.submit(client, INFO, 1080)
        self.assertEqual(other["task_id"], TASK + "-cap-1080")
        self.assertFalse(other["existing"])

    def test_queued_video_rechecks_account_episode_and_track_before_transfer(self):
        def launch(folder, fields, fd, job):
            return w.finish_video(folder, fields, Mock(queued=True), job)
        self.enterContext(patch.object(w, "launch", launch))
        self.enterContext(patch.object(w, "download", return_value="ok"))
        c = Mock(mid=100)
        fresh = Mock(mid=100)
        self.enterContext(patch.object(w, "Client", return_value=fresh))
        fresh.login.return_value = {"logged_in": True}
        fresh.detail.return_value = dict(cid=15)
        track = dict(quality_id=80, tier=1080)
        c.select.return_value = ("expired", track)
        fresh.select.return_value = ("new", track)
        def submit():
            return w.submit(c, dict(INFO, cid=15), 1080)
        self.assertEqual(submit(), "ok")
        self.assertEqual(w.download.call_args.args[2], "new")
        fresh.mid = 101
        with self.assertRaisesRegex(w.Problem, "登录状态"):
            submit()
        fresh.mid = 100
        fresh.detail.return_value = dict(cid=16)
        with self.assertRaisesRegex(w.Problem, "分集"):
            submit()
        fresh.detail.return_value = dict(cid=15)
        fresh.select.return_value = ("changed", dict(quality_id=64, tier=720))
        with self.assertRaisesRegex(w.Problem, "源流规格"):
            submit()
        w.download.assert_called_once()


class RiskMessages(unittest.IsolatedAsyncioTestCase):
    async def test_local_poll_and_one_warning_per_event(self):
        pool = Mock()
        warning = dict(state="paused", risk_alert="alert", protection=dict(
            paused=True, event=4, remaining_seconds=900))
        pool.request = AsyncMock(return_value=warning)
        monitor = Alerts(pool)
        monitor.POLL = 0.001
        session = AsyncMock()
        with patch("bilibili_mcp_pro.alerts.desktop_warning", new_callable=AsyncMock) as desktop:
            await monitor.observe(dict(task_id="test", state="queued"), session)
            await asyncio.wait_for(monitor.watches["test"], 2)
            await monitor.observe(warning, session)
            pool.request.assert_awaited_once_with(dict(op="status", task="test"))
            desktop.assert_awaited_once()
            session.send_log_message.assert_awaited_once()
            self.assertNotIn("test", str(session.send_log_message.await_args))
        await monitor.close()
        self.assertFalse(monitor.watches)

    async def test_warning_channel_failure_does_not_break_call(self):
        monitor = Alerts(Mock())
        session = AsyncMock()
        session.send_log_message.side_effect = BrokenPipeError
        with patch("bilibili_mcp_pro.alerts.desktop_warning", side_effect=OSError):
            await monitor.observe(dict(risk_alert="test"), session)
        await monitor.close()
