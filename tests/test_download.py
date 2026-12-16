"""Offline tests for the worker/adapter boundary and DASH failover."""
from pathlib import Path
import signal
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from bilibili_mcp_pro import worker as w, runtime

INFO = dict(bvid="BV0000000001", duration_seconds=595, part=1)
VIDEO = ["https://v.bilivideo.com/track"]
AUDIO = [f"https://a{i}.bilivideo.cn/track?signature=synthetic-marker" for i in range(3)]


class TransferTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "task"
        self.folder.mkdir()

    def test_third_audio_candidate_is_available_without_restarting_video(self):
        def fake_adapter(cmd, **kw):
            self.assertNotIn("synthetic-marker", str(cmd))
            lines = kw["input"].decode().splitlines()
            if AUDIO[2] not in lines[1:]:
                return Mock(returncode=2)
            self.assertEqual(lines, VIDEO + [""] + AUDIO)
            (Path(kw["cwd"]) / "video.mp4").write_bytes(b"test")
            return Mock(returncode=0)

        with patch.object(w, "run_adapter", side_effect=fake_adapter) as run, \
                patch.object(w, "inspect_video", return_value={"audio": True}) as probe:
            streams = (80, VIDEO, AUDIO, "h264")
            self.assertTrue(w.download(self.folder, INFO, streams, "")["audio"])
            run.assert_called_once()
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[1:], (595, True, "h264"))
        self.assertEqual((self.folder / "task.mp4").read_bytes(), b"test")

    def test_stage_failure_does_not_publish_or_leak(self):
        for code, message in [(10, "视频轨"), (20, "音频轨"), (21, "HTTP 302"),
                              (30, "合并"), (31, "写入"), (124, "超时"), (1, "适配器")]:
            with self.subTest(code=code), patch.object(w, "run_adapter", return_value=Mock(returncode=code)):
                with self.assertRaisesRegex(w.Problem, message) as exc:
                    w.download(self.folder, INFO, (80, VIDEO, AUDIO, "h264"), "")
                self.assertNotIn("synthetic-marker", str(exc.exception))
                self.assertEqual(list(self.folder.iterdir()), [])

    def test_filter_and_deduplicate(self):
        track = dict(baseUrl=VIDEO[0], backupUrl=VIDEO + ["https://[", "http://bad.example/", "https://a.bilivideo.cn/\n"])
        self.assertEqual(w.cdn_urls(track), VIDEO)

    def test_timeout_terminates_process_group(self):
        with patch.object(runtime.subprocess, "Popen") as popen, patch.object(runtime.os, "killpg") as kill:
            proc = popen.return_value.__enter__.return_value
            proc.communicate.side_effect = subprocess.TimeoutExpired("adapter", 7200)
            result = runtime.run_adapter(["adapter"], input=b"")
            self.assertEqual(result.returncode, 124)
            self.assertTrue(popen.call_args.kwargs["start_new_session"])
            kill.assert_called_once_with(proc.pid, signal.SIGKILL)
            proc.wait.assert_called_once()
