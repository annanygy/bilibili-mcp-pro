"""Offline coverage for public discovery and account-scoped lists."""
import io
import json
import unittest
from unittest.mock import Mock, patch

from bilibili_mcp_pro import worker

tool = worker.discovery_tool
VIDEO = dict(bvid="BV0000000001", title="示例", duration=125, stat=dict(view=98), uri="PRIVATE")


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(mid=88)
        self.api = self.client.api

    def test_hot(self):
        self.api.return_value = dict(list=[VIDEO, VIDEO])
        result = tool(self.client, "hot", kind="ranking", limit=1, rid=3)
        self.api.assert_called_once_with("web-interface/ranking/v2", type="all", rid=3)
        self.assertEqual([v["rank"] for v in result["results"]], [1])
        self.assertEqual(result["results"][0]["views"], 98)
        self.assertNotIn("PRIVATE", str(result))
        tool(self.client, "hot", page=2, limit=5)
        self.api.assert_called_with("web-interface/popular", pn=2, ps=5)
        self.api.return_value = dict(trending=dict(list=[dict(keyword="咖啡")]))
        self.assertEqual(tool(self.client, "hot", kind="trending")["results"][0]["keyword"], "咖啡")
        with self.assertRaises(worker.Problem):
            tool(self.client, "hot", kind="weekly", rid=3)
        self.api.side_effect = [dict(list=[dict(number=51)]), dict(list=[VIDEO])]
        self.assertEqual(tool(self.client, "hot", kind="weekly")["week"], 51)
        self.api.assert_called_with("web-interface/popular/series/one", number=51)

    def test_weekly_index_is_not_reported_as_success(self):
        self.api.side_effect = [dict(list=[dict(number=404), dict(number=403, name="第403期", subject="主题")]),
                                worker.Problem("-352")]
        result = tool(self.client, "hot", kind="weekly", week=403)
        self.assertEqual(result["issue"], "第403期")
        self.assertTrue(result["url"].endswith("?num=403"))
        self.assertEqual(result["subject"], "主题")
        self.assertIn("-352", result["error"])
        self.assertTrue(result["partial"])
        self.assertNotIn("results", result)

    def test_profile_still_available_on_submission_failure(self):
        self.api.return_value = dict(card=dict(mid="42", name="<em>A</em>", fans=44))
        self.client.search.side_effect = worker.Problem("PRIVATE")
        result = tool(self.client, "user", uid=42)
        self.assertIn("warning", result)
        self.assertNotIn("PRIVATE", str(result))
        self.assertEqual(result["name"], "A")
        with self.assertRaises(worker.Problem):
            tool(self.client, "user", uid=43)

    @patch.object(worker.request, "build_opener")
    def test_live_no_session(self, build):
        data = dict(room_id=88, short_id=22, live_status=1, stream="PRIVATE")
        build.return_value.open.return_value = io.BytesIO(json.dumps(dict(code=0, data=data)).encode())
        result = tool(self.client, "live", room_id=22)
        self.assertEqual((result["room_id"], result["status"]), (88, "直播中"))
        self.assertNotIn("PRIVATE", str(result))
        self.assertFalse(build.return_value.open.call_args.args[0].has_header("Cookie"))
        self.api.assert_not_called()

    def test_no_private_data_without_login_or_for_other_folder(self):
        self.client.mid = None
        with self.assertRaises(worker.Problem):
            tool(self.client, "account", kind="watch_later")
        self.api.assert_not_called()
        self.client.mid = 88
        self.api.return_value = dict(list=[dict(id=73, title="示例")])
        with self.assertRaises(worker.Problem):
            tool(self.client, "account", kind="favorites", folder_id=99)
        self.api.assert_called_once_with("v3/fav/folder/created/list-all", up_mid=88)
        with self.assertRaises(worker.Problem):
            tool(self.client, "account", kind="add")
        self.api.side_effect = [self.api.return_value, dict(info=dict(media_count=1), medias=[VIDEO])]
        result = tool(self.client, "account", kind="favorites", folder_id=73, page=2)
        self.assertEqual(result["results"][0]["bvid"], VIDEO["bvid"])
        self.api.assert_called_with("v3/fav/resource/list", media_id=73, pn=2, ps=10, platform="web")

    def test_lists_limit_and_allowlist(self):
        row = dict(VIDEO, progress=-1, view_at=100)
        self.api.return_value = dict(list=[row, row])
        for kind in ("history", "watch_later"):
            result = tool(self.client, "account", kind=kind, limit=1)
            self.assertNotIn("PRIVATE", str(result))
            self.assertEqual(len(result["results"]), 1)
            self.assertTrue(result["results"][0]["finished"])
        dynamic = dict(desc=dict(text="你好"), major=dict(archive=VIDEO))
        self.api.return_value = dict(items=[dict(modules=dict(module_dynamic=dynamic), id_str="777")])
        result = tool(self.client, "account", kind="feed")
        self.assertNotIn("PRIVATE", str(result))
        self.assertEqual(result["results"][0]["video"]["bvid"], VIDEO["bvid"])
