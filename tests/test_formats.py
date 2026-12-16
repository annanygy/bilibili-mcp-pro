"""Offline coverage for advanced Bilibili DASH selection and final-file checks."""
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from bilibili_mcp_pro import worker as w


INFO = dict(bvid="BV0000000002", cid=2, part=1, duration_seconds=11, title="样片", part_title="第一集")
BASE = INFO["bvid"] + "-p1"


def track(qn, codec, width, height, fps):
    return dict(id=qn, codecid=codec, width=width, height=height, frameRate=fps, bandwidth=12345,
                baseUrl=f"https://v.bilivideo.com/{qn}/source")


class AdvancedFormats(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.sample = root / "sample.mp4"
        self.sample.write_bytes(b"test")
        files = patch.object(w, "ROOT", root)
        files.start()
        self.addCleanup(files.stop)
        self.client = w.Client()
        self.client.open = MagicMock()
        self.video = [track(80, 7, 1920, 1080, "30"), track(112, 12, 1920, 1080, "29.970"),
                      track(116, 7, 1920, 1080, "60000/1001"), track(120, 13, 3840, 2160, "60"),
                      track(125, 12, 3840, 2160, "59.996"), track(126, 12, 3840, 2160, "30"),
                      track(127, 13, 7680, 4320, "30")]
        self.audio = [dict(bandwidth=1000, baseUrl="https://a.bilivideo.cn/track")]
        self.client.api = Mock(return_value=dict(dash=dict(video=self.video, audio=self.audio)))

    def choose(self, **options):
        return self.client.select(INFO, w.DownloadSpec(**options))[1]

    def test_query_all_without_exposing_track_urls(self):
        data = self.client.formats(INFO)
        self.assertNotIn("bilivideo", json.dumps(data))
        self.assertEqual({t["quality_id"] for t in data["formats"]}, {80, 112, 116, 120, 125, 126, 127})
        self.assertEqual(self.client.api.call_args.kwargs["qn"], 127)
        self.assertEqual([t["quality_id"] for t in self.client.formats(INFO, 1080)["formats"]],
                         [116, 112, 80])

    def test_legacy_and_exact_tiers(self):
        self.assertEqual(self.choose()["quality_id"], 80)
        self.assertEqual(self.choose(height="auto")["quality_id"], 127)
        self.assertEqual(self.choose(height=2160)["quality_id"], 120)
        self.assertEqual(self.choose(height=2160, dynamic_range="hdr", fps=60, codec="hevc")["quality_id"], 125)
        self.assertEqual(self.choose(height=1080, fps=60)["quality_id"], 116)
        self.assertEqual(self.choose(quality_id=112)["quality_id"], 112)
        self.assertEqual(self.choose(dynamic_range="dolby_vision")["quality_id"], 126)
        self.assertEqual(self.choose(dynamic_range="hdr")["tier"], 2160)

    def test_strict_matching_and_opt_in_lower_tier(self):
        self.video[4].update(width=1080, height=1920)
        spec = dict(height=2160, fps=60, dynamic_range="hdr")
        with self.assertRaisesRegex(w.Problem, "1080×1920.*hdr hevc"):
            self.choose(**spec)
        spec["quality_policy"] = "allow_lower"
        self.assertEqual(self.choose(**spec)["tier"], 1080)
        for change in [dict(codec="av1"), dict(fps=30), dict(quality_id=116), dict(dynamic_range="dolby_vision")]:
            with self.subTest(change=change), self.assertRaises(w.Problem):
                self.choose(**dict(spec, **change))
        self.assertFalse(w.fps_matches(None, 60))
        self.assertFalse(w.fps_matches(50, 60))
        self.assertTrue(w.fps_matches(w.frame_rate("30000/1001"), 30))
        self.assertIsNone(w.frame_rate("0/0"))

    def test_track_exclusion_and_login(self):
        streams, _ = self.client.select(INFO, w.DownloadSpec(content="video"))
        self.assertEqual(streams[2], [])
        streams, meta = self.client.select(INFO, w.DownloadSpec(content="audio"))
        self.assertEqual(streams[1], [])
        self.assertTrue(streams[2])
        self.assertFalse(meta)
        with self.assertRaises(w.Problem):
            w.DownloadSpec(content="audio", fps=60)
        self.audio.clear()
        with self.assertRaises(w.Problem):
            self.client.select(INFO, w.DownloadSpec(content="audio"))
        with patch.object(w.Client, "login", return_value=w.login_result("missing")), patch.object(w, "submit") as submit:
            self.assertIn("error", w.dispatch(dict(op="download", video=BASE, content="audio")))
            submit.assert_not_called()

    def test_task_separation_and_roundtrip(self):
        ids = set()
        for options in [{}, dict(height=480), dict(height=720), dict(codec="av1"), dict(height=2160), dict(height=2160, fps=60),
                        dict(height=2160, dynamic_range="hdr"), dict(height=2160, quality_policy="allow_lower"),
                        dict(quality_id=125), dict(content="audio"), dict(content="video")]:
            spec = w.DownloadSpec(**options)
            task = BASE + spec.task_suffix()
            self.assertRegex(task, "^" + w.TASK + "$")
            self.assertNotIn(task, ids)
            ids.add(task)
            self.assertEqual(w.task_spec(task, spec.fields()).fields(), spec.fields())
        for bad in ["-audio/..", "-av-2160-hdr-60-auto-strict-128", "-video-auto-sdr-60-auto-other-auto"]:
            self.assertIsNone(re.fullmatch(w.TASK, BASE + bad))

    def probe(self, **overrides):
        picture = dict(codec_type="video", codec_name="hevc", width=3840, height=2160,
                       avg_frame_rate="60000/1001", pix_fmt="yuv420p10le", color_primaries="bt2020",
                       color_space="bt2020nc", color_transfer="smpte2084")
        picture.update(overrides)
        data = dict(streams=[picture, dict(codec_type="audio", codec_name="aac")], format=dict(duration="11"))
        with patch.object(w.subprocess, "run", return_value=Mock(stdout=json.dumps(data))):
            return w.inspect_video(self.sample, 11, True, "hevc", spec=self.spec, selected=self.selected)

    def test_probe_hdr_mismatch_rejected_and_status_readback(self):
        self.spec = w.DownloadSpec(2160, "hevc", dynamic_range="hdr", fps=60)
        _, self.selected = self.client.select(INFO, self.spec)
        for overrides in [dict(color_transfer="bt709"), dict(color_transfer=None), dict(pix_fmt="yuv420p"),
                          dict(avg_frame_rate="30/1"), dict(width=1920, height=1080)]:
            with self.subTest(overrides=overrides), self.assertRaises(w.Problem):
                self.probe(**overrides)
        result = self.probe()
        folder = w.task_dir(BASE + self.spec.task_suffix())
        folder.mkdir()
        w.media_file(folder).write_bytes(self.sample.read_bytes())
        w.record(folder, dict(INFO, **self.spec.fields(), selected_tier=2160, quality_id=125), "completed", **result)
        status = w.status(folder.name)
        self.assertEqual((status["state"], status["fps"], status["bit_depth"]), ("completed", 59.9401, 10))
        self.assertEqual(status["color_transfer"], "smpte2084")
        self.assertEqual(status["dynamic_range"], "hdr")
        self.assertFalse(status["lowered"])
        self.assertTrue(w.submit(self.client, INFO, 2160, codec="hevc", dynamic_range="hdr", fps=60)["existing"])

    def test_pq_hlg_sdr_and_dolby_are_distinct(self):
        self.spec = w.DownloadSpec(2160, "hevc", dynamic_range="dolby_vision")
        _, self.selected = self.client.select(INFO, self.spec)
        with self.assertRaises(w.Problem):
            self.probe()
        dv = self.probe(side_data_list=[dict(side_data_type="DOVI configuration record", dv_profile=8)])
        self.assertEqual((dv["dynamic_range"], dv["dolby_vision_profile"]), ("dolby_vision", 8))
        self.assertEqual(w.picture_metadata(dict(color_transfer="arib-std-b67"))["dynamic_range"], "hdr")
        ten_bit = w.picture_metadata(dict(color_transfer="bt709", pix_fmt="yuv420p10le"))
        self.assertEqual((ten_bit["dynamic_range"], ten_bit["bit_depth"]), ("sdr", 10))

    def test_failed_selection_never_launches(self):
        with patch.object(w, "launch") as run:
            with self.assertRaises(w.Problem):
                w.submit(self.client, INFO, 2160, codec="av1", dynamic_range="hdr", fps=60)
            run.assert_not_called()
        self.assertFalse(list(w.ROOT.glob("*/status.json")))
        self.assertFalse(list(w.ROOT.glob("BV*")))
