"""No NAS, media requests, SSH keys or live login required."""
from pathlib import Path
import secrets
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from bilibili_mcp_pro import worker as w

BV = "BV0000000001"
TASK = BV + "-p1"
INFO = dict(bvid=BV, part=1, title="测试", part_title="第一集", duration_seconds=11)
META = dict(title="测试", part_title="第一集", requested_height=1080)


class SessionLogin(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name).resolve() / "session"
        patcher = patch.object(w, "SESSION_FILE", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = w.Client()
        self.client.request_json = Mock(return_value={"code": 0, "data": {"isLogin": True}})

    def save(self):
        value = secrets.token_urlsafe(24)
        self.path.write_text(f"SESSDATA={value}\n")
        self.path.chmod(0o600)
        return value

    def test_session_scoped_to_https_api(self):
        value = self.save()
        before = self.path.read_bytes()
        self.client.request_json.return_value["data"]["ignored"] = value
        result = self.client.login()
        self.assertTrue(result["logged_in"])
        self.assertIsNone(result["expires_at"])
        self.assertNotIn(value, w.json.dumps(result))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(len(self.client.jar), 1)
        for url in [w.API + "web-interface/nav", w.API + "player/playurl",
                    "http://api.bilibili.com/x/test", w.HOME, "https://b23.tv/abc",
                    "https://test.api.bilibili.com/x/test", "https://cdn.bilivideo.com/file"]:
            req = w.request.Request(url)
            self.client.jar.add_cookie_header(req)
            self.assertEqual(value in str(req.header_items()), url.startswith(w.API))

    def test_login_rotation_and_logout(self):
        self.save()
        self.assertTrue(self.client.login()["logged_in"])
        current = self.save()
        self.assertTrue(self.client.login()["logged_in"])
        self.assertTrue(next(iter(self.client.jar)).value == current)
        self.path.unlink()
        self.assertEqual(self.client.login()["state"], "missing")
        self.assertFalse(len(self.client.jar))
        self.assertEqual(self.client.request_json.call_count, 2)

    def test_overexposed_session_never_connects(self):
        self.save()
        self.path.chmod(0o644)
        self.assertEqual(self.client.login()["state"], "unreadable")
        self.client.request_json.assert_not_called()

    def test_bad_storage_never_connects(self):
        for contents in ("", "x" * 16385, "[]", "[SESSDATA=, SESSDATA=]"):
            self.path.write_text(contents)
            self.path.chmod(0o600)
            self.assertEqual(self.client.login()["state"], "unreadable")
        self.path.unlink()
        self.path.symlink_to(self.path.parent / "other")
        self.assertEqual(self.client.login()["state"], "unreadable")
        self.client.request_json.assert_not_called()

    def test_expired_is_distinct_from_unverified(self):
        self.save()
        for code, flag, expected in [(-101, False, "invalid"), (0, False, "invalid"),
                                     (-412, False, "unknown"), (0, None, "unknown")]:
            self.client.request_json.return_value = {"code": code, "data": {"isLogin": flag}}
            self.assertEqual(self.client.login()["state"], expected)
            self.assertFalse(len(self.client.jar))
        self.client.request_json.side_effect = TimeoutError()
        self.assertIsNone(self.client.login()["logged_in"])
        self.assertFalse(len(self.client.jar))

    def test_signed_in_queries_use_session_then_forget_it(self):
        self.save()
        for op in ("detail", "search", "download"):
            def check(*args, **kwargs):
                self.assertEqual(len(self.client.jar), 1)
                return INFO
            self.client.detail = self.client.search = check
            with patch.object(w, "Client", return_value=self.client), patch.object(w, "submit", check):
                result = w.dispatch(dict(op=op, video=BV, height=1080, keyword="查询",
                                         page=1, limit=1, kind="videos", order="click"))
            self.assertTrue(result["login"]["logged_in"])
            self.assertFalse(len(self.client.jar))

    def test_no_silent_guest_download(self):
        args = dict(op="download", video=BV, height=1080)
        self.client.detail = Mock(return_value=INFO)
        with patch.object(w, "Client", return_value=self.client), patch.object(w, "submit", return_value={}) as submit:
            self.assertIn("error", w.dispatch(args))
            self.client.detail.assert_not_called()
            submit.assert_not_called()
            result = w.dispatch(dict(args, allow_guest=True))
            self.assertFalse(result["login"]["logged_in"])
            submit.assert_called_once()

    def test_task_reads_never_require_login(self):
        with patch.object(w, "Client") as client, patch.object(w, "status", return_value={}):
            w.dispatch(dict(op="status", task=TASK))
            w.dispatch(dict(op="recent", limit=1))
            client.assert_not_called()


class PublicQueries(unittest.TestCase):
    def test_share_and_page(self):
        c = w.Client()
        self.assertEqual(c.resolve("【示例】 https://www.bilibili.com/video/" + BV + "/?p=2"), (BV, 2))
        self.assertEqual(c.resolve("m.bilibili.com/video/av123?p=2", 3), ("av123", 3))
        self.assertEqual(c.resolve(BV), (BV, 1))

    def test_mobile_punctuation_duplicate_and_explicit_part(self):
        c = w.Client()
        url = w.HOME + "video/" + BV
        for text in ("【教程】" + url + "?p=2。", "（" + url + "?p=02）", url + "?p=02&p=2",
                     "推荐 " + url + "?p=2，分享给朋友"):
            self.assertEqual(c.resolve(text), (BV, 2))
        for tail in ("?p=", "?p=0", "?p=2&p=3", "?p=&p=2", "?p=1.5", "?p=10000"):
            with self.subTest(tail=tail), self.assertRaises(w.Problem):
                c.resolve(url + tail)
            self.assertEqual(c.resolve(url + tail, 4), (BV, 4))
        for part in (True, 0, -1, 10000, "2"):
            with self.assertRaises(w.Problem):
                c.resolve(BV, part)
        for text in (url + "，" + url, url + "," + url, url + " " + url):
            with self.assertRaises(w.Problem):
                c.resolve(text)

    def test_short_link_only_uses_approved_target(self):
        c = w.Client()
        for target in ("https://unrelated.example/video/" + BV, w.HOME + "video/" + BV):
            c.open = Mock(side_effect=HTTPError("", 302, "", {"Location": target}, None))
            if target.startswith(w.HOME):
                self.assertEqual(c.resolve("https://b23.tv/abcXYZ?x=1"), (BV, 1))
            else:
                with self.assertRaises(w.Problem):
                    c.resolve("https://b23.tv/abcXYZ?x=1")
            c.open.assert_called_once_with("https://b23.tv/abcXYZ")

    def test_reject_bad_input_without_request(self):
        c = w.Client()
        c.open = Mock()
        for text in ["file:///tmp/a", "https://www.bilibili.com.invalid/video/" + BV,
                     "https://foo@www.bilibili.com/video/" + BV, "b23.tv/../xx",
                     w.HOME + "video/" + BV + "?p=0", "https://a https://b"]:
            with self.assertRaises(w.Problem):
                c.resolve(text)
        c.open.assert_not_called()

    def test_cdn_restrictions(self):
        allowed = "https://x.bilivideo.com/path"
        for url in ["http://x.bilivideo.com/a", "https://x.bilivideo.com.invalid/",
                    "https://x.bilivideo.com/#a", "https://user@x.bilivideo.cn/"]:
            self.assertEqual(w.cdn_urls(dict(baseUrl=url, backupUrl=[allowed])), [allowed])

    def test_search_whitelist(self):
        c = w.Client()
        c.open = Mock(return_value=Mock(__enter__=Mock(), __exit__=Mock()))
        c.api = Mock(return_value=dict(result=[dict(bvid=BV, title="<em>例子</em>", author="作者",
                                                     duration="0:11", play=8, extra="hidden")]))
        row = c.search("例子", 1, 1, "videos", "totalrank")["results"][0]
        self.assertEqual(row["title"], "例子")
        self.assertNotIn("extra", row)


class Jobs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.sample = base / "sample.mp4"
        self.sample.write_bytes(b"test")
        patcher = patch.object(w, "ROOT", base / "MCP")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.dir = w.task_dir(TASK)
        self.dir.mkdir(parents=True)

    def test_paths_and_symlinks(self):
        with self.assertRaises(w.Problem):
            w.task_dir("../" + TASK)
        (w.ROOT / (BV + "-p2")).symlink_to(self.dir)
        with self.assertRaises(w.Problem):
            w.task_dir(BV + "-p2")

    def test_quality_and_peak_space(self):
        c = w.Client()
        c.open = Mock(return_value=Mock(__enter__=Mock(), __exit__=Mock()))
        track = dict(id=32, codecid=7, baseUrl="https://x.bilivideo.com/path", bandwidth=10000)
        c.api = Mock(return_value=dict(dash=dict(video=[dict(track, id=80), track], audio=[track])))
        info = dict(INFO, cid=123)
        self.assertEqual(c.streams(info, 480)[0], 32)
        with patch.object(w.shutil, "disk_usage", return_value=Mock(free=1)):
            with self.assertRaisesRegex(w.Problem, "空间"):
                c.streams(info, 480)
        c.api.return_value["is_preview"] = True
        with self.assertRaisesRegex(w.Problem, "预览"):
            c.streams(info, 480)

    def test_missing_tool_guard(self):
        with patch.object(w, "FFMPEG", "nonexistent-transcoder"), self.assertRaisesRegex(w.Problem, "FFmpeg"):
            w.submit(Mock(), INFO, 1080)

    def test_existing_and_modified(self):
        client = Mock()
        video = self.dir / (TASK + ".mp4")
        video.write_bytes(b"abc")
        w.record(self.dir, META, "completed", bytes=3, seconds=10.1, width=480, height=852, audio=True)
        self.assertTrue(w.submit(client, INFO, 1080)["existing"])
        client.streams.assert_not_called()
        self.assertEqual(w.dispatch(dict(op="recent", limit=1))["tasks"][0]["state"], "completed")
        video.write_bytes(b"changed")
        self.assertEqual(w.status(TASK)["state"], "file_changed")
        self.assertNotIn("path", w.status(TASK))

    def test_lock_and_interrupted(self):
        w.record(self.dir, META, "running")
        with w.directory_lock(self.dir) as fd:
            self.assertTrue(w.acquire(fd))
            self.assertEqual(w.status(TASK)["state"], "running")
            self.assertTrue(w.submit(Mock(), INFO, 1080)["existing"])
        self.assertEqual(w.status(TASK)["state"], "interrupted")

    def test_mismatch_is_not_success(self):
        data = dict(streams=[dict(codec_type="video", width=16, height=16)], format=dict(duration=11))
        with patch.object(subprocess, "run", return_value=Mock(stdout=w.json.dumps(data))):
            with self.assertRaises(w.Problem):
                w.inspect_video(self.sample, 11, True)
            with self.assertRaises(w.Problem):
                w.inspect_video(self.sample, 100, False)
