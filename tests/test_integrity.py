"""Offline checks for required tracks and immutable publication digests."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_article import CV, PIC, PNG, article
from test_codec import INFO, TASK, track
from bilibili_mcp_pro import transfer
from bilibili_mcp_pro import worker as w


class FileIntegrity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.sample = root / "sample.mp4"
        self.sample.write_bytes(b"test")
        self.enterContext(patch.multiple(w, ROOT=root, guard=w.AccountGuard(root)))
        self.addCleanup(w._content_digest.cache_clear)

    def test_no_audio_is_not_an_av_source(self):
        client = w.Client()
        client.mid = 1
        dash = dict(video=[track(80, 7)])
        client.api = Mock(return_value=dict(dash=dash))
        for tracks in (None, [], [dict(bandwidth=10)]):
            dash["audio"] = tracks
            with self.subTest(audio=tracks), patch.object(w, "launch") as launch:
                self.assertFalse(client.formats(INFO)["audio"])
                with self.assertRaisesRegex(w.Problem, "音轨"):
                    w.submit(client, INFO, 1080)
                launch.assert_not_called()
                self.assertFalse(w.task_dir(TASK).exists())
                streams, _ = client.select(INFO, w.DownloadSpec(content="video"))
                self.assertEqual(streams[2], [])

    def test_missing_audio_rejected_at_process_boundary_and_final_probe(self):
        video = [track(80, 7)["baseUrl"]]
        with patch.object(w.subprocess, "run") as run, patch.object(w, "run_adapter") as adapter, \
                patch.object(transfer.http.client, "HTTPSConnection") as net:
            with self.assertRaisesRegex(w.Problem, "音轨"):
                w.download(w.ROOT, INFO, (80, video, [], "h264"))
            with self.assertRaises(transfer.Failure):
                transfer.run(INFO["bvid"], "80", "av", video, [])
            net.assert_not_called()
            adapter.assert_not_called()
            run.assert_not_called()
            output = dict(streams=[dict(codec_type="video", width=8, height=8, codec_name="h264")],
                          format=dict(duration=10))
            run.return_value.stdout = json.dumps(output)
            for sound in (True, False):
                with self.assertRaisesRegex(w.Problem, "音轨"):
                    w.inspect_video(self.sample, 10, sound, spec=w.DownloadSpec())
            self.assertFalse(w.inspect_video(self.sample, 10, False, spec=w.DownloadSpec(content="video"))["audio"])

    def publish(self, mode="av"):
        spec = w.DownloadSpec(content=mode)
        folder = w.task_dir(TASK + spec.task_suffix())
        folder.mkdir()
        dest = w.media_file(folder)
        fields = dict(title="示例", part_title="第一集", **spec.fields())

        def adapter(cmd, **kwargs):
            if "cwd" in kwargs:
                (Path(kwargs["cwd"]) / dest.name).write_bytes(b"abcdef")
                return Mock(returncode=0)
            tracks = []
            if mode != "audio":
                tracks.append(dict(codec_type="video", width=640, height=360, codec_name="h264"))
            if mode != "video":
                tracks.append(dict(codec_type="audio", codec_name="aac"))
            return Mock(stdout=json.dumps(dict(streams=tracks, format=dict(duration=10))))

        streams = (80, [] if mode == "audio" else ["v"], [] if mode == "video" else ["a"], "h264")
        with patch.object(w, "run_adapter", side_effect=adapter), \
                patch.object(w.subprocess, "run", side_effect=adapter):
            report = w.download(folder, INFO, streams, spec=spec)
        self.assertEqual(report["sha256"], hashlib.sha256(b"abcdef").hexdigest())
        w.record(folder, fields, "completed", **report)
        return dest

    def test_identical_size_replacement_and_same_inode_edit_are_detected(self):
        for mode in ("av", "audio", "video"):
            dest = self.publish(mode)
            task = dest.parent.name
            with patch.object(w, "_content_digest", side_effect=AssertionError("unexpected full read")):
                checked = w.status(task)
                self.assertEqual(checked["integrity"], "metadata_match")
                self.assertEqual(checked["audio"], mode != "video")
            old = dest.stat()
            if mode == "av":
                replacement = w.ROOT / "other"
                replacement.write_bytes(b"fedcba")
                os.replace(replacement, dest)
            else:
                dest.write_bytes(b"fedcba")
            os.utime(dest, ns=(old.st_atime_ns, old.st_mtime_ns))
            changed = w.status(task)
            self.assertEqual(changed["state"], "file_changed")
            self.assertNotIn("path", changed)
        self.assertEqual([row["state"] for row in w.recent_tasks(3)], ["file_changed"] * 3)

    def test_metadata_only_change_rechecks_once_without_updating_record(self):
        dest = self.publish()
        old = dest.stat()
        os.utime(dest, ns=(old.st_atime_ns, old.st_mtime_ns - 1_000_000_000))
        misses = w._content_digest.cache_info().misses
        record = dest.parent / "status.json"
        before = record.read_bytes()
        for _ in range(3):
            self.assertEqual(w.status(TASK)["integrity"], "sha256_verified")
        self.assertEqual(w._content_digest.cache_info().misses, misses + 1)
        self.assertEqual(record.read_bytes(), before)

    def test_legacy_limited_check_and_silent_av_never_counted_as_success(self):
        folder = w.task_dir(TASK)
        folder.mkdir()
        w.media_file(folder).write_bytes(b"old")
        fields = dict(title="示例", part_title="第一集", requested_height=1080, bytes=3,
                      seconds=10, width=16, height=16, audio=True)
        w.record(folder, fields, "completed")
        result = w.status(TASK)
        self.assertEqual(result["state"], "completed")
        self.assertEqual(result["integrity"], "legacy_size_only")
        self.assertIn("旧任务", result["integrity_warning"])
        self.assertNotIn("sha256", result)
        for audio in (False, None):
            w.record(folder, dict(fields, audio=audio), "completed")
            with patch.object(w, "launch") as launch:
                result = w.submit(Mock(), INFO, 1080)
                self.assertEqual(result["state"], "file_changed")
                self.assertIn("音轨", result["reason"])
                self.assertNotIn("path", result)
                launch.assert_not_called()

    def test_article_digest_binds_names_images_and_markdown(self):
        client = w.Client()
        client.api = Mock(return_value=article(f'<p>文字</p><img src="{PIC}">'))
        info, body = client.article(CV)
        folder = w.task_dir(CV)
        folder.mkdir()
        with patch.object(w, "public_bytes", return_value=PNG):
            report = w.archive_article(folder, info, body, True)
        w.record(folder, info, "completed", **report)
        result = w.status(CV)
        self.assertEqual(result["integrity"], "metadata_match")
        self.assertEqual(result["manifest_sha256"], report["manifest_sha256"])
        for name in ("0001.png", "article.md"):
            path = folder / "article" / name
            original = path.read_bytes()
            path.write_bytes(b"X" + original[1:])
            self.assertEqual(w.status(CV)["state"], "file_changed")
            path.write_bytes(original)
            self.assertEqual(w.status(CV)["integrity"], "sha256_verified")
        (folder / "article/0001.png").rename(folder / "article/0001.jpg")
        self.assertEqual(w.status(CV)["state"], "file_changed")
