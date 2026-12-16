"""Offline DASH selection, task isolation and publication checks."""
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from bilibili_mcp_pro import worker as w


INFO = dict(bvid="BV0000000001", part=1, title="示例", part_title="第一集",
            cid=123, duration_seconds=10)
TASK = INFO["bvid"] + "-p1"


def track(qn, code):
    return dict(id=qn, codecid=code, bandwidth=10000, width=1920, height=1080,
                baseUrl=f"https://x.bilivideo.com/{qn}/{code}", extra="private")


class CodecTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.sample = root / "sample.mp4"
        self.sample.write_bytes(b"test")
        patcher = patch.object(w, "ROOT", root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = w.Client()
        self.client.open = MagicMock()
        self.videos = [track(80, 12), track(80, 7), track(64, 13), track(32, 13)]
        self.client.api = Mock(return_value=dict(dash=dict(video=self.videos, audio=[track(1, 0)])))

    def test_formats_allowlist_and_upper_bound(self):
        self.videos.extend([track(80, 100), dict(track(80, 13), baseUrl="https://example.org")])
        with patch.object(w.shutil, "disk_usage", side_effect=AssertionError):
            data = self.client.formats(INFO, 1080)
        self.assertEqual([row["codec"] for row in data["formats"]], ["h264", "hevc", "av1", "av1"])
        self.assertNotIn("bilivideo", json.dumps(data))
        self.assertNotIn("private", json.dumps(data))
        self.assertEqual([row["quality_id"] for row in self.client.formats(INFO, 720)["formats"]],
                         [64, 32])
        self.client.api.return_value["is_preview"] = True
        with self.assertRaisesRegex(w.Problem, "预览"):
            self.client.formats(INFO, 1080)

    def test_auto_and_explicit_streams(self):
        for codec, expected, qn in [("auto", 7, 80), ("h264", 7, 80),
                                    ("hevc", 12, 80), ("av1", 13, 64)]:
            with self.subTest(codec=codec):
                quality, urls, audio, selected = self.client.streams(INFO, 1080, codec)
                self.assertEqual((quality, selected), (qn, w.CODECS[expected]))
                self.assertEqual(urls, [track(qn, expected)["baseUrl"]])
                self.assertTrue(audio)
        self.assertEqual(self.client.streams(INFO, 480, "av1")[0], 32)

    def test_no_silent_fallback(self):
        with patch.object(w, "start_job") as launch:
            with self.assertRaisesRegex(w.Problem, "av1"):
                w.submit(self.client, INFO, 720, codec="hevc")
            with self.assertRaises(w.Problem):
                w.submit(self.client, INFO, 720, codec="../")
            launch.assert_not_called()
        self.assertFalse(list(w.ROOT.glob("*/status.json")))

    def test_separate_task_per_codec_and_cap(self):
        for codec, height, suffix in [("auto", 1080, ""), ("hevc", 1080, "-hevc-1080"),
                                      ("av1", 720, "-av1-720"), ("av1", 480, "-av1-480")]:
            with patch.object(w, "start_job", return_value=1):
                task = w.submit(self.client, INFO, height, codec=codec)
            self.assertEqual(task["task_id"], TASK + suffix)
            self.assertEqual(task["requested_codec"], codec)
            self.assertFalse(task["existing"])
            self.assertNotIn("bilivideo", json.dumps(task))
        for invalid in ["-auto-720", "-av1", "-hevc-720/abc", "-h264-9999"]:
            self.assertIsNone(re.fullmatch(w.TASK, TASK + invalid))

    def test_verified_codec_before_publication(self):
        data = dict(streams=[dict(codec_type="video", width=16, height=16, codec_name="hevc")],
                    format=dict(duration=10))
        with patch.object(w.subprocess, "run", return_value=Mock(stdout=json.dumps(data))):
            self.assertEqual(w.inspect_video(self.sample, 10, False, "hevc")["codec"], "hevc")
            with self.assertRaisesRegex(w.Problem, "编码"):
                w.inspect_video(self.sample, 10, False, "av1")

    def test_mismatched_output_not_published(self):
        def simulate_download(*args, **kwargs):
            if "cwd" in kwargs:
                (Path(kwargs["cwd"]) / "video.mp4").write_bytes(b"test")
                return Mock(returncode=0)
            return Mock(stdout=json.dumps(dict(streams=[dict(codec_type="video", codec_name="av1"),
                                                        dict(codec_type="audio", codec_name="aac")],
                                               format=dict(duration=10))))

        task = w.task_dir(TASK + "-hevc-1080")
        task.mkdir()
        with patch.object(w, "run_adapter", simulate_download), patch.object(w.subprocess, "run", simulate_download):
            with self.assertRaisesRegex(w.Problem, "编码"):
                w.download(task, INFO, (80, ["mock"], ["audio"], "hevc"), "")
        self.assertEqual(list(task.iterdir()), [])
