"""Offline tests for shared attachment storage and comment sampling."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from bilibili_mcp_pro import worker as w

INFO = dict(bvid="BV0000000002", part=1, aid=10)


class Attachments(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        override = patch.object(w, "ROOT", self.root)
        override.start()
        self.addCleanup(override.stop)

    def test_snapshot_integrity(self):
        a = w.save_extra(INFO, "zh-CN.srt", "样本")
        self.assertFalse(a["existing"])
        self.assertEqual(a["sha256"], hashlib.sha256("样本".encode()).hexdigest())
        self.assertTrue(w.save_extra(INFO, "zh-CN.srt", "样本")["existing"])
        self.assertNotEqual(a["path"], w.save_extra(INFO, "zh-CN.srt", "更新")["path"])
        original = Path(a["path"])
        original.write_text("损坏")
        with self.assertRaises(w.Problem):
            w.save_extra(INFO, "zh-CN.srt", "样本")
        self.assertEqual(original.read_text(), "损坏")

    def test_path_safety(self):
        for suffix in ("../bad.srt", "a/a.ass", "x", "x.sh"):
            with self.assertRaises(w.Problem):
                w.save_extra(INFO, suffix, "内容")
        (self.root / "extras").symlink_to(self.root)
        with self.assertRaises(w.Problem):
            w.save_extra(INFO, "danmaku.ass", "内容")


def reply(i):
    return dict(rpid_str=str(i), like=23, rcount=5, member=dict(uname="private-name"),
                content=dict(message=f"内容{i} https://example.org/private-url"),
                replies=[dict(content=dict(message="跟帖"), like=1)] * 3)


class Comments(unittest.TestCase):
    def test_dedup_pagination_and_redaction(self):
        client = Mock()
        cursor = dict(all_count=100, pagination_reply=dict(next_offset="private-offset"))
        client.signed_api.side_effect = [
            dict(top_replies=[reply(1)], replies=[reply(1), reply(2)], cursor=cursor),
            dict(replies=[reply(2), reply(3)], cursor=cursor),
            dict(replies=[reply(4), reply(1)], cursor=dict(is_end=True)),
        ]
        d = w.comments_tool(client, INFO, scan_pages=5, replies=1)
        self.assertEqual(d["unique_count"], 4)
        self.assertEqual(d["samples"]["hot"]["pages"], 2)
        self.assertEqual(d["samples"]["time"]["received"], 2)
        self.assertTrue(d["comments"][0]["pinned"])
        self.assertEqual(d["comments"][0]["sources"], ["hot", "time"])
        self.assertEqual(len(d["comments"][0]["replies"]), 1)
        self.assertNotIn("private", str(d))
        args = client.signed_api.call_args_list
        self.assertEqual([json.loads(c.kwargs["pagination_str"])["offset"] for c in args],
                         ["", "private-offset", ""])

    def test_both_sorts_survive_limit(self):
        c = Mock()
        c.signed_api.side_effect = [dict(replies=[reply(1), reply(2)]), dict(replies=[reply(3)])]
        d = w.comments_tool(c, INFO, limit=2, replies=0)
        self.assertEqual([x["sources"] for x in d["comments"]], [["hot"], ["time"]])
        self.assertFalse(d["comments"][0]["replies"])

    def test_account_no_guest(self):
        client = Mock()
        client.login.return_value = w.login_result("missing")
        with patch.object(w, "Client", return_value=client):
            self.assertIn("error", w.dispatch(dict(op="account", kind="history")))
        client.api.assert_not_called()
        client.jar.clear.assert_called_once()
