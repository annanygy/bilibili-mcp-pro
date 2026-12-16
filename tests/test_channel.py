"""Exercise the installed worker protocol through isolated local pipes."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from bilibili_mcp_pro import bili_channel as wire, worker

LOCAL = [sys.executable, "-IB", "-m", "bilibili_mcp_pro.worker", "reads"]
TASK = "BV0000000001-p1"
REQUEST = dict(op="status", task=TASK)
META = dict(title="测试", part_title="第一集", requested_height=1080)


class ReadChannels(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "files"
        self.root.mkdir()
        self.extra = self.root / "version-marker"
        self.extra.touch()
        self.enterContext(patch.dict(os.environ, BILI_DOWNLOAD_DIR=str(self.root),
                                     BILI_STATE_DIR=str(self.root.parent / "state")))
        self.enterContext(patch.object(wire, "SOURCES", (*wire.SOURCES, self.extra)))
        self.pool = wire.ReadPool(LOCAL, size=1)
        self.channel = self.pool.channels[0]
        self.addAsyncCleanup(self.pool.close)

    async def test_reuse_reads_actual_record_and_file_each_time(self):
        folder = self.root / TASK
        folder.mkdir()
        self.assertIn("error", await self.pool.request(REQUEST))
        process = self.channel.process
        worker.record(folder, META, "completed", bytes=3, seconds=10.1, width=480, height=852, audio=True)
        worker.media_file(folder).write_bytes(b"abc")
        self.assertEqual((await self.pool.request(REQUEST))["state"], "completed")
        worker.media_file(folder).write_bytes(b"changed")
        self.assertEqual((await self.pool.request(REQUEST))["state"], "file_changed")
        self.assertIs(self.channel.process, process)
        self.extra.write_text("changed")
        self.assertEqual((await self.pool.request(REQUEST))["state"], "file_changed")
        self.assertIsNot(self.channel.process, process)
        self.assertIsNotNone(process.returncode)

    async def test_writes_blocked_on_both_sides(self):
        for op, mode in [("download", ""), ("article_download", ""), ("subtitles", "srt"),
                         ("danmaku", "xml"), ("chapters", "ogm"), ("new_op", "text")]:
            with self.assertRaises(ValueError):
                await self.pool.request(dict(op=op, mode=mode))
        self.assertIsNone(self.channel.process)
        with self.assertRaises(EOFError):
            await self.channel.exchange(dict(op="download"))

    async def test_distinct_results_under_concurrency(self):
        pool = wire.ReadPool(fixture("echo"))
        self.addAsyncCleanup(pool.close)
        calls = [dict(op="search", keyword=f"中文{i}\\n\n' + 1") for i in range(32)]
        results = await asyncio.gather(*(pool.request(c) for c in calls))
        self.assertEqual(results, calls)
        self.assertEqual(len({c.process.pid for c in pool.channels}), 2)
        self.assertTrue(all(c.seq > 0 for c in pool.channels))

    async def test_cancel_discards_late_result(self):
        self.channel.command = fixture("slow")
        task = asyncio.create_task(self.pool.request(dict(op="search")))
        for i in range(200):
            if (self.root / "started").exists():
                break
            await asyncio.sleep(.01)
        self.assertTrue((self.root / "started").exists())
        old = self.channel.process
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIsNotNone(old.returncode)
        self.assertEqual(await self.pool.request(REQUEST), REQUEST)
        self.assertIsNot(self.channel.process, old)

    async def test_closed_channel_recovered_once(self):
        self.channel.command = fixture("fail_once")
        self.assertEqual(await self.pool.request(REQUEST), REQUEST)
        self.assertEqual(self.channel.seq, 2)

    async def test_invalid_sequence_never_accepted(self):
        self.channel.command = fixture("bad_sequence")
        with self.assertRaises(ValueError):
            await self.pool.request(REQUEST)
        self.assertIsNone(self.channel.process)

    async def test_login_is_rechecked_and_private_lists_fail_closed(self):
        self.channel.command = fixture("login")
        flag = self.root / "on"
        flag.touch()
        self.assertEqual((await self.pool.request(dict(op="login")))["state"], "active")
        process = self.channel.process
        flag.unlink()
        reply = await self.pool.request(dict(op="account", kind="history"))
        self.assertIn("error", reply)
        self.assertEqual(reply["login"]["state"], "missing")
        self.assertIs(self.channel.process, process)


class RecordReads(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        override = patch.object(worker, "ROOT", self.root)
        override.start()
        self.addCleanup(override.stop)
        self.folder = self.root / TASK
        self.folder.mkdir()

    def test_finish_between_first_read_and_lock(self):
        worker.record(self.folder, META, "running")
        def just_finished(fd, *, shared):
            self.assertTrue(shared)
            worker.record(self.folder, META, "failed", reason="校验失败")
            return True
        with patch.object(worker, "acquire", side_effect=just_finished):
            self.assertEqual(worker.status(TASK)["state"], "failed")

    def test_reader_is_not_a_download(self):
        worker.record(self.folder, META, "running")
        with worker.directory_lock(self.folder) as reader, worker.directory_lock(self.folder) as writer:
            self.assertTrue(worker.acquire(reader, shared=True))
            self.assertEqual(worker.status(TASK)["state"], "interrupted")
            with self.assertRaisesRegex(worker.Problem, "尚未提交"):
                worker.acquire_writer(writer)
            worker.fcntl.flock(reader, worker.fcntl.LOCK_UN)
            self.assertTrue(worker.acquire_writer(writer))
            self.assertEqual(worker.status(TASK)["state"], "running")
            self.assertFalse(worker.acquire_writer(reader))

    def test_symlink_not_read_or_ranked(self):
        fake = self.root / "other"
        fake.write_text(json.dumps(dict(META, state="running", updated_at=1)))
        (self.folder / "status.json").symlink_to(fake)
        with self.assertRaises(worker.Problem):
            worker.status(TASK)
        self.assertEqual(worker.recent_tasks(1), [])


class Identity(unittest.TestCase):
    def test_video_and_part_mismatch_rejected_before_further_requests(self):
        client = worker.Client()
        valid = dict(bvid="BV0000000001", aid=123, pages=[dict(page=1, cid=55)])
        for ref, bad in [("av124", valid), ("BV0000000002", valid),
                         ("av123", dict(valid, pages=[dict(page=2, cid=55)])),
                         ("av123", dict(valid, pages=[dict(page=1, cid=0)]))]:
            with patch.object(client, "api", return_value=bad), self.assertRaises(worker.Problem):
                client.detail(ref)


def fixture(mode):
    return [sys.executable, "-IB", str(Path(__file__).resolve()), mode]


def fixture_worker(mode):
    """Override only the network-facing functions; never send code through the pipe."""
    def query(args, source=None):
        if mode == "echo":
            time.sleep(.002)
        elif mode == "slow" and args["op"] == "search":
            (worker.ROOT / "started").touch()
            time.sleep(.2)
        elif mode == "fail_once":
            flag = worker.ROOT / "once"
            if not flag.exists():
                flag.touch()
                os._exit(1)
        elif mode == "bad_sequence":
            print("[999,{}]", flush=True)
        return args

    def fake_login(client):
        return worker.login_result("active" if (worker.ROOT / "on").exists() else "missing")

    worker.configure_guard()
    if mode == "login":
        worker.Client.login = fake_login
    else:
        worker.query = query
    worker.serve_reads(wire.READS)


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] in {"echo", "slow", "fail_once", "bad_sequence", "login"}:
        fixture_worker(sys.argv[1])
    else:
        unittest.main()
