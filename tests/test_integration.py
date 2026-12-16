"""Exercise the installed entry point and a real background process, completely offline."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from bilibili_mcp_pro import worker as w


class Installed(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="mcp test ")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.files = self.base / "media files"
        self.env = dict(HOME=str(self.base), BILI_STATE_DIR=str(self.base / "auth"),
                        BILI_DOWNLOAD_DIR=str(self.files), PATH=os.environ["PATH"])
        self.exe = str(Path(sys.executable).parent / "bilibili-mcp-pro")

    def cli(self, *args, **variables):
        return subprocess.run([self.exe, *args], cwd=self.base, env={**self.env, **variables},
                              input="", capture_output=True, text=True, timeout=10)

    def test_doctor_and_unsafe_paths(self):
        result = self.cli("doctor", BILI_FFPROBE="intentionally-missing-probe")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["download_dir"], str(self.files))
        self.assertIsNone(json.loads(result.stdout)["ffprobe"])
        self.assertEqual(self.cli("doctor", BILI_STATE_DIR=str(self.files / "auth")).returncode, 2)
        self.assertEqual(self.cli("doctor", BILI_DOWNLOAD_DIR="relative").returncode, 2)
        self.assertEqual(self.cli("login").returncode, 2)
        self.assertFalse(list(self.base.iterdir()))

    def test_mcp(self):
        asyncio.run(asyncio.wait_for(self.stdio(), timeout=30))

    async def stdio(self):
        cfg = StdioServerParameters(command=self.exe, args=[], cwd=str(self.base), env=self.env)
        async with stdio_client(cfg) as streams, ClientSession(*streams) as session:
            await session.initialize()
            tools = {t.name: t for t in (await session.list_tools()).tools}
            self.assertEqual(set(tools), {"login_status", "search_bilibili", "video_info", "video_formats",
                                          "download_video", "article_info", "download_article",
                                          "download_status", "recent_downloads",
                                          "protection_status", "video_overview", "video_subtitles", "video_chapters",
                                          "video_danmaku", "video_comments", "bilibili_hot", "bilibili_user",
                                          "live_room", "bilibili_account"})
            for name, tool in tools.items():
                self.assertEqual(tool.annotations.readOnlyHint, name not in (
                    "download_video", "download_article", "video_subtitles", "video_chapters", "video_danmaku"))
                self.assertFalse({"cookie", "password", "session", "token", "path"} & tool.inputSchema["properties"].keys())
            async def call(name, **args):
                reply = await session.call_tool(name, args)
                self.assertFalse(reply.isError)
                return json.loads(reply.content[0].text)
            self.assertFalse((await call("protection_status"))["paused"])
            self.assertFalse(self.files.exists())
            self.assertEqual([p.name for p in (await session.list_prompts()).prompts], ["summarize_bilibili"])
            self.assertIn("error", await call("bilibili_account", kind="history"))
            self.assertEqual((await call("login_status"))["state"], "missing")
            self.assertEqual((await call("recent_downloads"))["tasks"], [])
            self.assertIn("error", await call("download_video", video="av123", height=2160, fps=60, codec="hevc"))
            self.assertIn("error", await call("download_article", article="cv123"))
            task = "BV0000000001-p1-av-2160-hdr-60-hevc-strict-125"
            self.assertIn("error", await call("download_status", task_id=task))
            self.assertTrue((await session.call_tool("download_status", {"task_id": "../file"})).isError)
            self.assertTrue((await session.call_tool("search_bilibili", {"scan_pages": 6})).isError)
            self.assertEqual([p.name for p in self.files.iterdir()], [".guard"])

    def test_detached_article_after_parent_exit(self):
        code = """
from bilibili_mcp_pro import worker as w
from unittest.mock import Mock
client = w.Client()
client.api = Mock(return_value=dict(id=123, title="Article", author=dict(name="Author"),
                                    content="<p>Example</p>" * 8000))
assert w.article_job(client, "cv123", False)["state"] == "running"
"""
        subprocess.run([sys.executable, "-IB", "-c", code], env=self.env, cwd=self.base, check=True, timeout=15)
        with patch.object(w, "ROOT", self.files):
            for _ in range(200):
                result = w.status("cv123-text")
                if result["state"] != "running":
                    break
                time.sleep(0.05)
            self.assertEqual(result["state"], "completed")
            self.assertEqual(Path(result["path"]).read_text().count("Example"), 8000)
            self.assertFalse(list(self.files.rglob(".work-*")))

    def test_launch_error_is_recorded_without_details(self):
        with patch.object(w, "ROOT", self.files), patch.object(w, "start_job", side_effect=OSError("private")):
            client = w.Client()
            client.api = lambda *a, **kw: dict(id=123, title="A", author=dict(name="B"), content="<p>C</p>")
            with self.assertRaises(w.Problem):
                w.article_job(client, "cv123", False)
            result = w.status("cv123-text")
            self.assertEqual(result["state"], "failed")
            self.assertNotIn("private", str(result))
