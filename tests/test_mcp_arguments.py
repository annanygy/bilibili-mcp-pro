"""Check real MCP tools/list and tools/call over local in-memory streams."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from bilibili_mcp_pro import server


BV = "BV0000000001"


class ToolArguments(unittest.TestCase):
    def test_mcp_protocol(self):
        asyncio.run(self.check_arguments())

    async def check_arguments(self):
        from mcp.shared.memory import create_connected_server_and_client_session

        async def rejected(name, args, field):
            reply = await client.call_tool(name, args)
            self.assertTrue(reply.isError, (name, field))
            self.assertIn(field, reply.content[0].text)
            self.assertNotIn("do-not-echo", reply.content[0].text)
            dispatch.assert_not_awaited()

        with patch.object(server, "call", AsyncMock(return_value={"ok": True})) as dispatch, \
                patch.object(asyncio, "create_subprocess_exec", side_effect=AssertionError("offline")) as launch:
            async with create_connected_server_and_client_session(server.mcp) as client:
                tools = (await client.list_tools()).tools
                self.assertEqual(len(tools), 19)
                prompts = (await client.list_prompts()).prompts
                self.assertIn("summarize_bilibili", [p.name for p in prompts])
                prompt = await client.get_prompt("summarize_bilibili", {"video": BV})
                self.assertIn(BV, prompt.messages[0].content.text)
                self.assertIn("video_overview", prompt.messages[0].content.text)
                samples = dict(video=BV, article="cv123", task_id=BV + "-p1", kind="history", uid=1, room_id=2)
                for tool in tools:
                    self.assertIs(tool.inputSchema["additionalProperties"], False)
                    args = {key: samples[key] for key in tool.inputSchema.get("required", [])}
                    self.assertFalse((await client.call_tool(tool.name, args)).isError, tool.name)
                    dispatch.assert_awaited_once()
                    dispatch.reset_mock()
                    await rejected(tool.name, dict(args, unknown_field="do-not-echo"), "unknown_field")
                    for key, field in tool.inputSchema["properties"].items():
                        bad = 0 if field.get("type") == "boolean" else True
                        await rejected(tool.name, {**args, key: bad}, key)
                for name, args, field in [
                    ("download_video", dict(video=BV, resolution="4K"), "resolution"),
                    ("download_video", dict(video=BV, part_number=3), "part_number"),
                    ("download_video", dict(video=BV, part=True), "part"),
                    ("download_video", dict(video=BV, part="3"), "part"),
                    ("download_video", dict(video=BV, allow_guest="true"), "allow_guest"),
                    ("download_video", dict(video=BV, height=2160.0), "height"),
                    ("download_video", dict(video=BV, fps=60.0), "fps"),
                    ("download_video", dict(video=BV, codec="do-not-echo"), "codec"),
                    ("download_video", dict(height=2160), "video"),
                    ("download_article", dict(article="cv123", include_images=0), "include_images"),
                    ("video_overview", dict(video=BV, lang="en"), "lang"),
                    ("video_overview", dict(video=BV, sections='["comments"]'), "sections"),
                    ("video_subtitles", dict(video=BV, lang="null"), "lang"),
                    ("video_subtitles", dict(video=BV, transcript_sha256="bad"), "transcript_sha256"),
                    ("video_danmaku", dict(video=BV, expected_cid=True), "expected_cid"),
                    ("search_bilibili", dict(keyword="摄影", min_like=1000), "min_like"),
                    ("search_bilibili", dict(keyword="摄影", min_likes="1001"), "min_likes"),
                    ("search_bilibili", dict(keyword="摄影", min_views=False), "min_views"),
                    ("search_bilibili", dict(keyword="摄影", scan_pages=6), "scan_pages"),
                    ("bilibili_account", dict(kind="history", page=True), "page"),
                ]:
                    await rejected(name, args, field)

                for name, args in [
                    ("protection_status", {}),
                    ("download_video", dict(video=BV, part=3, height=2160, fps=60, codec="hevc",
                                            quality_policy="strict", allow_guest=False)),
                    ("download_video", dict(video=BV, part=None, height="auto")),
                    ("download_status", dict(task_id=BV + "-p1-cap-720")),
                    ("download_article", dict(article="cv123", include_images=False)),
                    ("video_overview", dict(video=BV, sections=["comments", "formats"])),
                    ("video_subtitles", dict(video=BV, lang="ai-zh", offset=1500, transcript_sha256="a" * 64)),
                    ("video_danmaku", dict(video=BV, expected_cid=22, start_seconds=900)),
                    ("search_bilibili", dict(keyword="摄影", min_views=0, scan_pages=5, min_likes=1001)),
                ]:
                    result = await client.call_tool(name, args)
                    self.assertFalse(result.isError, name)
                    dispatch.assert_awaited_once()
                    for field, value in args.items():
                        dest = "task" if field == "task_id" else field
                        self.assertEqual(dispatch.await_args.kwargs[dest], value)
                    dispatch.reset_mock()
            launch.assert_not_awaited()


class TransportBoundary(unittest.IsolatedAsyncioTestCase):
    async def test_only_plain_json_goes_to_write_worker(self):
        child = Mock(returncode=0, communicate=AsyncMock(return_value=(b'{"ok":true}', b"")))
        args = {"video": "example with spaces and quotes ' \""}
        with patch.object(server, "pool", AsyncMock()) as pool, \
                patch.object(asyncio, "create_subprocess_exec", return_value=child) as start:
            self.assertEqual(await server._request("download", **args), {"ok": True})
            pool.request.assert_not_awaited()
            self.assertEqual(start.await_args.args, (*server.WORKER, "once"))
            child.communicate.assert_awaited_once()
            self.assertEqual(json.loads(child.communicate.await_args.args[0]), dict(op="download", **args))

    async def test_failed_write_never_retried_or_echoed(self):
        child = Mock(returncode=0, communicate=AsyncMock(return_value=(b"unexpected details", b"")))
        with patch.object(asyncio, "create_subprocess_exec", return_value=child) as start:
            reply = await server._request("article_download", article="cv123")
            self.assertIn("recent_downloads", reply["error"])
            self.assertNotIn("unexpected", str(reply))
            start.assert_awaited_once()

    async def test_read_failure_does_not_launch_write_worker(self):
        with patch.object(server, "pool", AsyncMock()) as pool, \
                patch.object(asyncio, "create_subprocess_exec") as start:
            pool.request.side_effect = EOFError
            self.assertIn("error", await server._request("subtitles", mode="text", video=BV))
            start.assert_not_awaited()
            pool.request.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
