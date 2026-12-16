import io
import json
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree

from bilibili_mcp_pro import worker


def varint(n):
    return bytes([n]) if n < 128 else bytes([128 | (n & 127)]) + varint(n >> 7)


def row(ms, text, mode=1):
    body = (b'\x10' + varint(ms) + b'\x18' + varint(mode) + b'\x32\x06secret\x3a' +
            varint(len(text.encode())) + text.encode())
    return b'\x0a' + varint(len(body)) + body


def response(data):
    source = io.BytesIO(data)
    source.headers = {}
    return source


class DanmakuTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(vars(worker)))
        worker.save_extra = lambda info, suffix, text: dict(suffix=suffix, text=text)
        self.client = Mock()
        self.info = dict(bvid="BV0000000002", part=2, duration_seconds=540, cid=222)
        self.client.open.side_effect = lambda url: response(
            row(360000, "b", 5) if "segment_index=2" in url else
            row(1000, "a") + row(0, "a") + row(15000, "C") + row(1200, "hidden", 7))

    def tool(self, mode="stats", **kwargs):
        return worker.danmaku_tool(self.client, self.info, mode, **kwargs)

    def test_stats(self):
        stats = self.tool(block_keywords=["c"])
        self.assertEqual(stats["count"], 3)
        self.assertEqual(stats["blocked"], 1)
        self.assertEqual(stats["peaks"][0], {"start_seconds": 0, "count": 2})
        self.assertEqual(stats["frequent"][0], {"text": "a", "count": 2})

    def test_binary_length_123_and_actual_json_denial(self):
        guard = worker.guard = Mock()
        binary = row(100, "a" * 109)
        self.assertTrue(binary.startswith(b'\n{'))
        self.client.open.side_effect = [response(binary), response(b'\n{"code":-412}')]
        self.assertEqual(self.tool(end_seconds=1)["count"], 1)
        guard.check_json.assert_not_called()
        with self.assertRaises(worker.Problem):
            self.tool(end_seconds=1)
        guard.check_json.assert_called_once_with({"code": -412})

    def test_range(self):
        self.assertEqual(self.tool(start_seconds=1, end_seconds=360)["count"], 2)
        self.assertEqual(self.client.open.call_count, 1)
        self.assertEqual(self.tool(start_seconds=360)["count"], 1)
        self.assertIn("oid=222&segment_index=2", self.client.open.call_args.args[0])
        with self.assertRaises(worker.Problem):
            self.tool(start_seconds=540)

    def test_deadline_continuation_pins_part_and_filters(self):
        worker.REQUEST_DEADLINE = 41
        clock = worker.time = Mock()
        clock.monotonic.side_effect = [0, 20]
        page = self.tool("lines", start_seconds=1, limit=1, block_keywords=["c"])
        self.assertEqual(self.client.open.call_count, 1)
        self.assertEqual((page["end_seconds"], page["remaining_seconds"]), (360, 180))
        self.assertFalse(page["complete"])
        query = page["next_query"]
        self.assertEqual(query.pop("video"), self.info["bvid"])
        self.assertEqual(query.pop("part"), self.info["part"])
        self.assertEqual(query["mode"], "lines")
        self.assertEqual(query["block_keywords"], ["c"])
        self.assertEqual(query["limit"], 1)
        self.assertEqual(query["expected_cid"], 222)
        self.assertEqual((query["start_seconds"], query["end_seconds"]), (360, 540))
        worker.REQUEST_DEADLINE = None
        last = self.tool(**query)
        self.assertEqual([r["seconds"] for r in last["lines"]], [360])
        self.assertTrue(last["complete"])
        self.assertIsNone(last["next_query"])
        self.info["cid"] += 1
        with self.assertRaisesRegex(worker.Problem, "已变化"):
            self.tool(**query)
        self.assertEqual(self.client.open.call_count, 2)

    def test_memory_limit_rolls_back_entire_segment(self):
        source = [row(1000, "甲"), row(360000, "乙") + row(360001, "丙")]
        self.client.open.side_effect = lambda url: response(source[int(url.split("=")[-1]) - 1])
        for key, budget in (("_DM_PAGE_ROWS", 2), ("_DM_PAGE_BYTES", 6)):
            original = getattr(worker, key)
            setattr(worker, key, budget)
            first = self.tool()
            self.assertEqual((first["count"], first["next_start_seconds"]), (1, 360))
            last = self.tool(start_seconds=first["next_start_seconds"])
            self.assertEqual(last["count"], 2)
            self.assertTrue(last["complete"])
            with self.assertRaises(worker.Problem):
                self.tool("xml")
            setattr(worker, key, original)
        worker._DM_PAGE_ROWS = 1
        with self.assertRaisesRegex(worker.Problem, "缩小"):
            self.tool(start_seconds=360)

    def test_never_export_a_partial_file(self):
        worker.save_extra = Mock(side_effect=AssertionError)
        self.info["duration_seconds"] = 21601
        with self.assertRaisesRegex(worker.Problem, "分段"):
            self.tool("json")
        self.client.open.assert_not_called()
        worker.REQUEST_DEADLINE = 41
        clock = worker.time = Mock()
        clock.monotonic.side_effect = [0, 20]
        with self.assertRaisesRegex(worker.Problem, "时间不足"):
            self.tool("ass", end_seconds=540)
        self.assertEqual(self.client.open.call_count, 1)
        worker.save_extra.assert_not_called()

    def test_sample_and_exports(self):
        sampled = self.tool("lines", limit=2)
        self.assertTrue(sampled["sampled"])
        self.assertEqual([x["seconds"] for x in sampled["lines"]], [0, 360])
        data = self.tool("json")
        self.assertEqual(data["suffix"], "danmaku.json")
        self.assertNotIn("secret", data["text"])
        self.assertEqual(len(json.loads(data["text"])), 4)
        self.assertEqual(self.tool("ass")["text"].count("Dialogue:"), 4)

    def test_escape(self):
        self.client.open.side_effect = lambda url: response(row(100, r"a & {\pos(0,0)}\N"))
        self.assertNotIn(r"\pos(0,0)", self.tool("ass", end_seconds=3)["text"])
        root = ElementTree.fromstring(self.tool("xml", end_seconds=3)["text"])
        self.assertIn("a &", root.findtext("d"))

    def test_no_partial_output(self):
        for data in (b'\x0a\x99', b'\x0a\x01', b'{"code":-1}', b'\x10\x01', b''):
            self.client.open.side_effect = [response(row(0, "first")), response(data)]
            with self.subTest(data=data):
                if data:
                    with self.assertRaises(worker.Problem):
                        self.tool("ass")
                else:
                    self.assertEqual(self.tool()["count"], 1)
