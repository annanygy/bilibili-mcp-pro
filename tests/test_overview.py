"""Offline parity, concurrency and failure isolation for video_overview."""
import threading
import unittest
from unittest.mock import Mock, patch

from bilibili_mcp_pro import worker as w
from test_danmaku import response, row


INFO = dict(bvid="BV0000000002", part=1, aid=10, cid=123, duration_seconds=200)
PLAYER = dict(view_points=[dict(content="章节", **{"from": 0, "to": 2})],
              subtitle=dict(subtitles=[dict(lan="ai-zh", subtitle_url="//aisubtitle.hdslb.com/test")]))


class OverviewTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(vars(w)))
        w._subtitle_body = Mock(return_value=[
            {"from": 0, "to": 1, "content": "甲"}, {"from": 1, "to": 2, "content": "乙"}])
        self.real_fetch = w._dm_fetch
        w._dm_fetch = Mock(return_value=([dict(text="好", seconds=12)], INFO["duration_seconds"]))
        w.api_close = Mock()
        w.api_release = Mock()
        w.save_extra = Mock(side_effect=AssertionError)
        self.addCleanup(w.save_extra.assert_not_called)
        self.client = w.Client()
        self.client.mid = 42
        self.client.wbi_images = {}
        self.tool = w.overview_tool

    def test_shared_player_and_parity(self):
        self.client.signed_api = Mock(return_value=PLAYER)
        result = self.tool(self.client, INFO, ["chapters", "subtitles", "chapters"], subtitle_limit=1)
        self.client.signed_api.assert_called_once_with("player/wbi/v2", aid=10, cid=123)
        self.assertEqual(result["info"], INFO)
        self.assertFalse(result["partial"])
        self.assertFalse(result["complete"])
        self.assertEqual(result["continuations"], {"subtitles": result["subtitles"]["next_query"]})
        self.assertEqual(result["subtitles"], w.subtitle_tool(self.client, INFO, limit=1))
        self.assertEqual(result["subtitles"]["next_offset"], 1)
        self.assertEqual(result["chapters"], w.chapter_tool(self.client, INFO))
        self.assertNotIn("hdslb", str(result))
        w.api_close.assert_not_called()

    def test_connections_closed_when_pool_is_absent(self):
        del w.api_release
        self.client.signed_api = Mock(return_value=PLAYER)
        result = self.tool(self.client, INFO, ["chapters", "danmaku"])
        self.assertFalse(result["partial"])
        w.api_close.assert_called_once()

    def test_parallel_independent_clients(self):
        barrier = threading.Barrier(4, timeout=4)
        clients = []
        self.client.jar.set_cookie(w.http.cookiejar.Cookie(
            0, "sample", "example", None, False, w.SESSION_HOST, False, False,
            "/x/", True, True, None, True, None, None, {}))

        def started(c):
            self.assertEqual([k.name for k in c.jar], ["sample"])
            clients.append(c)
            barrier.wait()

        def api(c, endpoint, **kw):
            if endpoint == "player/wbi/v2":
                started(c)
                return PLAYER
            if endpoint == "v2/reply/wbi/main":
                started(c)
                return {"replies": [dict(rpid=kw["mode"], content=dict(message="示例"))]}
            raise AssertionError

        def fetch(c, *args):
            started(c)
            return [dict(text="好", seconds=23)], INFO["duration_seconds"]

        w._dm_fetch = fetch
        with patch.object(w.Client, "signed_api", api):
            result = self.tool(self.client, INFO, comment_limit=1)
        self.assertFalse(result["partial"])
        self.assertTrue(result["complete"])
        self.assertEqual(result["continuations"], {})
        self.assertNotIn("formats", result)
        self.assertEqual(result["comments"]["unique_count"], 2)
        self.assertEqual(result["comments"]["returned"], 1)
        self.assertEqual(result["danmaku"]["peaks"][0]["start_seconds"], 20)
        self.assertEqual(len({id(c.jar) for c in clients}), 4)
        self.assertEqual([c.mid for c in clients], [42] * 4)
        self.assertEqual(len(self.client.jar), 1)
        self.assertTrue(all(not len(c.jar) for c in clients if c is not self.client))
        self.assertEqual(w.api_release.call_count, 3)
        w.api_close.assert_not_called()

    def test_over_six_hours_continues_without_skips_or_double_counting(self):
        info = dict(INFO, duration_seconds=21601)
        w._dm_fetch = self.real_fetch
        w._subtitle_body.return_value = [
            {"from": i, "to": i + 1, "content": str(i)} for i in range(1051)]
        visited = []

        def fetch(client, url):
            index = int(url.split("=")[-1])
            visited.append(index)
            start = (index - 1) * 360000
            # The exact boundary appears in both packets. It belongs only to
            # the second packet's half-open interval. The final second is short.
            return response(row(start, "开头") + row(start + 359999, "末尾") + row(start + 360000, "越界"))

        def api(client, endpoint, **kwargs):
            return PLAYER if endpoint == "player/wbi/v2" else {"replies": []}

        with patch.object(w.Client, "open", fetch), patch.object(w.Client, "signed_api", api):
            result = self.tool(self.client, info)
            self.assertFalse(result["partial"])
            self.assertFalse(result["complete"])
            self.assertEqual(result["subtitles"]["returned"], 1051)
            self.assertEqual(result["continuations"], {"danmaku": result["danmaku"]["next_query"]})
            self.assertEqual(len(visited), 30)
            page = result["danmaku"]
            ranges = []
            total = 0
            while True:
                ranges.append((page["start_seconds"], page["end_seconds"]))
                self.assertEqual(page["remaining_seconds"], 21601 - page["end_seconds"])
                self.assertEqual(page["requested_end_seconds"], 21601)
                self.assertEqual(page["complete"], page["end_seconds"] == 21601)
                total += page["count"]
                if page["complete"]:
                    self.assertIsNone(page["next_query"])
                    break
                query = page["next_query"].copy()
                self.assertEqual(query.pop("video"), info["bvid"])
                self.assertEqual(query.pop("part"), info["part"])
                self.assertEqual(query["start_seconds"], page["end_seconds"])
                self.assertLess(len(ranges), 4)
                page = w.danmaku_tool(self.client, info, **query)
        self.assertEqual(ranges, [(0, 10800), (10800, 21600), (21600, 21601)])
        self.assertEqual(total, 121)
        self.assertEqual(visited, list(range(1, 62)))

    def test_parallel_comments_match_serial_and_do_not_expose_intermediates(self):
        def reply(i):
            return dict(rpid=i, like=i, content=dict(message=f"发言{i}"))

        def api(c, endpoint, **kwargs):
            ids = (1, 3, 4) if kwargs["mode"] == 3 else (5, 1, 6)
            return dict(top_replies=[reply(2)], replies=list(map(reply, ids)))

        with patch.object(w.Client, "signed_api", api):
            expected = w.comments_tool(self.client, INFO, limit=4)
            result = self.tool(self.client, INFO, ["comments", "comments"], comment_limit=4)
        self.assertEqual(result, dict(info=INFO, partial=False, comments=expected))
        self.assertEqual(result["comments"]["unique_count"], 6)
        self.assertNotIn("rpid", str(result))
        w.api_release.assert_called_once()
        w.api_close.assert_not_called()

    def test_errors_are_scoped_and_redacted(self):
        self.client.signed_api = Mock(return_value=PLAYER)
        w._subtitle_body.side_effect = ValueError("private-url")
        w.comment_sample = Mock(side_effect=TimeoutError("private-url"))
        formats = dict(formats=[dict(codec="hevc")])
        with patch.object(w.Client, "formats", return_value=formats):
            result = self.tool(self.client, INFO, ["subtitles", "chapters", "comments", "formats"])
        self.assertTrue(result["partial"])
        self.assertEqual(result["formats"], formats)
        self.assertEqual(result["chapters"]["count"], 1)
        self.assertEqual(set(result["errors"]), {"subtitles", "comments"})
        self.assertNotIn("private-url", str(result))
        self.assertEqual(w.api_release.call_count, 3)
        w.api_close.assert_not_called()

    def test_incomplete_sort_never_appears_as_combined(self):
        def sample(c, info, kind):
            if kind == "time":
                raise TimeoutError("private-url")
            return {"private-id": 1}

        w.comment_sample = sample
        w.merge_comments = Mock()
        result = self.tool(self.client, INFO, ["comments", "danmaku"])
        w.merge_comments.assert_not_called()
        self.assertTrue(result["partial"])
        self.assertIn("time", result["errors"]["comments"])
        self.assertEqual(result["danmaku"]["count"], 1)
        self.assertNotIn("private", str(result))
        self.assertEqual(w.api_release.call_count, 2)
        w.api_close.assert_not_called()

    def test_shared_request_failure_and_empty_tracks(self):
        self.client.signed_api = Mock(side_effect=[w.Problem("播放器失败"), {}])
        keys = ["subtitles", "chapters"]
        result = self.tool(self.client, INFO, keys)
        self.assertEqual(result["errors"], {k: "播放器失败" for k in keys})
        result = self.tool(self.client, INFO, keys)
        self.assertFalse(result["partial"])
        self.assertEqual(result["chapters"]["count"], 0)
        self.assertEqual(result["subtitles"]["available"], [])
        self.assertFalse(result["complete"])
        self.assertEqual(result["continuations"], {})
        self.assertEqual(self.client.signed_api.call_count, 2)

    def test_no_exports_or_account_reads(self):
        for sections in ([], ["download"], ["account"], "comments", ["srt"], ["formats", "history"]):
            with self.assertRaises(w.Problem):
                self.tool(self.client, INFO, sections)
