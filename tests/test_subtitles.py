import json
import threading
from test_keepalive import Wire, packet
import unittest
from unittest.mock import Mock, patch

from bilibili_mcp_pro import worker


class SubtitleTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(vars(worker)))
        self.client = Mock()
        self.info = dict(bvid="BV0000000002", part=2, aid=123, cid=456)
        self.url = "//aisubtitle.hdslb.com/subtitle/test"
        self.data = {"subtitle": {"subtitles": [
            dict(lan="en", lan_doc="English", subtitle_url=self.url),
            dict(lan="ai-zh", lan_doc="中文", subtitle_url=self.url),
            dict(lan="zh-CN", lan_doc="中文", subtitle_url=self.url),
        ]}}
        self.client.signed_api.return_value = self.data
        self.save = worker.save_extra = Mock(return_value={"state": "completed"})
        self.body = [{"from": 0, "to": 0.9998, "content": "甲"},
                     {"from": 3601.01, "to": 3602.72, "content": r"{\b1}乙"}]

    def tool(self, mode="text", **kwargs):
        return worker.subtitle_tool(self.client, self.info, mode, **kwargs)

    def test_tracks(self):
        worker._subtitle_body = Mock(side_effect=AssertionError)
        listing = self.tool("list")
        self.client.signed_api.assert_called_once_with("player/wbi/v2", aid=123, cid=456)
        self.assertNotIn(self.url, str(listing))
        self.assertTrue(listing["available"][1]["ai"])
        self.assertIn("error", self.tool(lang="fr"))
        self.data.clear()
        self.assertEqual(self.tool("srt")["available"], [])
        self.save.assert_not_called()

    def test_subtitle_paging_and_formats(self):
        worker._subtitle_body = Mock(return_value=self.body)
        page = self.tool(limit=1)
        self.assertEqual(page["lang"], "zh-CN")
        self.assertEqual(page["next_offset"], 1)
        self.assertEqual(page["cues"][0]["end_ms"], 1000)
        self.assertIsNone(self.tool(offset=1)["next_offset"])
        self.assertTrue(self.tool(lang="ai-zh")["ai"])
        self.assertEqual(self.tool(lang="English")["lang"], "en")
        for mode, expected in [("srt", "01:00:01,010 --> 01:00:02,720"),
                               ("txt", r"[01:00:01.010] {\b1}乙"),
                               ("ass", "Dialogue: 0,1:00:01.01,1:00:02.72"),
                               ("json", "start_ms")]:
            self.assertEqual(self.tool(mode)["state"], "completed")
            _, suffix, text = self.save.call_args.args
            self.assertEqual(suffix, "zh-CN." + mode)
            self.assertIn(expected, text)
            if mode == "ass":
                self.assertNotIn(r"{\b1}", text)
            if mode == "json":
                self.assertEqual(json.loads(text)[1]["start_ms"], 3601010)
        self.body[1]["to"] = 1
        with self.assertRaises(worker.Problem):
            self.tool("srt")

    def test_long_transcript_and_explicit_limit(self):
        body = [{"from": i, "to": i + 1, "content": str(i)} for i in range(1051)]
        worker._subtitle_body = Mock(return_value=body)
        page = self.tool()
        self.assertTrue(page["complete"])
        self.assertIsNone(page["next_query"])
        self.assertEqual((page["returned"], page["remaining_lines"]), (1051, 0))
        self.assertEqual([cue["text"] for cue in page["cues"]], list(map(str, range(1051))))
        page = self.tool(limit=200)
        self.assertFalse(page["complete"])
        self.assertEqual((page["returned"], page["remaining_lines"]), (200, 851))
        self.assertEqual(page["next_query"]["offset"], 200)
        self.assertEqual(page["next_query"]["limit"], 200)
        self.assertEqual(page["next_query"]["lang"], "zh-CN")
        self.assertNotIn(self.url, str(page))

    def test_paging_by_count_characters_and_encoded_size(self):
        for n, text in ((3201, "短句"), (12, "甲" * 8000), (1500, "🎵" * 20)):
            body = [{"from": i, "to": i + 1, "content": text} for i in range(n)]
            worker._subtitle_body = Mock(return_value=body)
            query = {"lang": "ai-zh"}
            seen = []
            while query:
                page = self.tool(**query)
                self.assertTrue(page["cues"])
                self.assertEqual(page["offset"], len(seen))
                self.assertLessEqual(len(page["cues"]), 1500)
                self.assertLessEqual(len(json.dumps(page["cues"], ensure_ascii=False).encode()), 160 << 10)
                self.assertLessEqual(sum(len(c["text"]) for c in page["cues"]), 30000)
                self.assertEqual(page["lang"], "ai-zh")
                seen.extend(c["start_ms"] // 1000 for c in page["cues"])
                self.assertEqual(page["remaining_lines"], n - len(seen))
                self.assertEqual(page["complete"], len(seen) == n)
                query = page["next_query"]
                if query:
                    query = query.copy()
                    self.assertEqual(query.pop("video"), self.info["bvid"])
                    self.assertEqual(query.pop("part"), self.info["part"])
                    self.assertEqual(query["transcript_sha256"], page["transcript_sha256"])
            self.assertEqual(seen, list(range(n)))
            self.assertGreater(worker._subtitle_body.call_count, 1)

    def test_continuation_rejects_changed_part_track_or_text(self):
        worker._subtitle_body = Mock(return_value=self.body)
        args = self.tool(limit=1)["next_query"]
        args.pop("video")
        args.pop("part")
        self.assertTrue(self.tool(**args)["complete"])
        with self.assertRaisesRegex(worker.Problem, "已变化"):
            self.tool(**dict(args, lang="en"))
        self.info["cid"] += 1
        with self.assertRaisesRegex(worker.Problem, "已变化"):
            self.tool(**args)
        self.info["cid"] -= 1
        self.body[0]["content"] = "丙"
        with self.assertRaisesRegex(worker.Problem, "已变化"):
            self.tool(**args)
        with self.assertRaises(worker.Problem):
            self.tool(offset=100)
        self.save.assert_not_called()

    def test_cdn(self):
        worker._api_local = threading.local()
        payload = json.dumps(dict(body=self.body)).encode()
        wire = Wire([packet(payload), b"HTTP/1.1 200 OK\r\nContent-Length: 100000000\r\n\r\n{}"])
        with patch("http.client.HTTPSConnection.connect", lambda conn: setattr(conn, "sock", wire)), \
                patch.object(worker.http.client.HTTPSConnection, "request", autospec=True,
                             side_effect=worker.http.client.HTTPSConnection.request) as send:
            for url in ["http:" + self.url, self.url.replace(".com", ".com.example"),
                        self.url.replace("//", "//user@"), "file:///tmp/data", ""]:
                with self.assertRaises(worker.Problem):
                    worker._subtitle_body(url)
            send.assert_not_called()
            self.assertEqual(worker._subtitle_body(self.url), self.body)
            connection, method, path = send.call_args.args
            self.assertEqual((connection.host, method, path), ("aisubtitle.hdslb.com", "GET", "/subtitle/test"))
            self.assertEqual(wire.calls, [False])
            with self.assertRaises(OSError):
                worker._subtitle_body(self.url)

    def test_no_cdn_redirect(self):
        worker._api_local = threading.local()
        wire = Wire([packet(status=b"302 Found", headers=b"Location: https://other.example/\r\n")])
        with patch("http.client.HTTPSConnection.connect", lambda conn: setattr(conn, "sock", wire)), \
                self.assertRaises(worker.error.HTTPError):
            worker._subtitle_body(self.url)
        self.assertEqual(wire.calls, [False])
        self.assertTrue(wire.closed)

    def test_chapters(self):
        chapters = worker.chapter_tool
        self.assertEqual(chapters(self.client, self.info, "ogm")["count"], 0)
        self.save.assert_not_called()
        self.data["view_points"] = [{"from": 0.99, "to": 2, "content": "A=B;C#"}]
        self.assertEqual(chapters(self.client, self.info)["chapters"][0]["end_ms"], 2000)
        chapters(self.client, self.info, "ffmetadata")
        text = self.save.call_args.args[2]
        self.assertIn("START=990\nEND=2000", text)
        self.assertIn(r"title=A\=B\;C\#", text)
        chapters(self.client, self.info, "ogm")
        self.assertIn("CHAPTER001=00:00:00.990", self.save.call_args.args[2])
