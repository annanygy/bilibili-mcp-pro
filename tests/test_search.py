"""Offline checks of video search filtering and ranking over Bilibili result pages."""
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import MagicMock, Mock, patch

from bilibili_mcp_pro import worker as w


BEIJING = timezone(timedelta(hours=8))
MIDNIGHT = int(datetime(2026, 1, 31, tzinfo=BEIJING).timestamp())


def video(index, **changes):
    row = dict(bvid=f"BV{index:010d}", title="<em>摄影</em>教程", author="作者", mid=123,
               pubdate=MIDNIGHT, duration="10:01", play=1000, favorites=30, like=50,
               danmaku=7, review=4, extra="private-field")
    row.update(changes)
    return row


class VideoSearch(unittest.TestCase):
    def setUp(self):
        self.client = w.Client()
        self.client.open = MagicMock()
        self.pages = {1: [video(1)]}
        self.client.api = Mock(side_effect=self.page)

    def page(self, endpoint, **params):
        self.assertEqual(endpoint, "web-interface/search/type")
        self.assertEqual(params["search_type"], "video")
        self.assertNotIn(params.get("order"), ("favorite_rate", "like_rate"))
        return dict(numPages=max(self.pages), result=self.pages[params["page"]])

    def search(self, order="totalrank", page=1, limit=10, **filters):
        return self.client.search("摄影", page, limit, "videos", order, **filters)

    def test_original_call_returns_public_metrics(self):
        data = self.search()
        self.assertNotIn("private-field", json.dumps(data))
        row, = data["results"]
        self.assertEqual(row["title"], "摄影教程")
        self.assertEqual((row["uid"], row["duration_seconds"], row["views"]), (123, 601, 1000))
        self.assertEqual((row["likes"], row["favorites"]), (50, 30))
        self.assertAlmostEqual(row["favorite_rate"], 0.03)
        self.assertAlmostEqual(row["like_rate"], 0.05)
        self.assertTrue(row["published_at"].startswith("2026-01-31"))

    def test_like_floor_before_order_and_limit_reports_missing(self):
        self.pages = {1: [video(1, like=1000), video(2, like=None), video(3, like=1001)],
                      2: [video(4, like=1050, play=2000), video(5, like=2000, play=1000)]}
        data = self.search(order="like_rate", min_likes=1001, limit=2, scan_pages=2)
        self.assertEqual([r["likes"] for r in data["results"]], [2000, 1001])
        self.assertEqual((data["missing_metrics"], data["matched_count"]), (1, 3))
        self.assertIn("warning", data)
        with self.assertRaises(w.Problem):
            self.search(min_likes=-1)
        with self.assertRaises(w.Problem):
            self.client.search("作者", 1, 5, "users", "totalrank", min_likes=1)

    def test_deduplicate_and_rank_across_pages_before_limit(self):
        self.pages = {
            2: [video(1, play=10000, favorites=200), video(2, favorites=40),
                video(3, duration="09:59", favorites=950)],
            3: [video(2, favorites=40), video(4, favorites=100),
                video(5, play=999, favorites=900)],
        }
        data = self.search("favorite_rate", page=2, limit=2, scan_pages=2,
                           min_duration_seconds=600, min_views=1000)
        self.assertEqual([c.kwargs["page"] for c in self.client.api.call_args_list], [2, 3])
        self.assertEqual(data["scanned_pages"], 2)
        self.assertEqual(data["duplicates_removed"], 1)
        self.assertEqual(data["unique_count"], 5)
        self.assertEqual(data["matched_count"], 3)
        self.assertEqual([row["bvid"] for row in data["results"]],
                         [video(4)["bvid"], video(2)["bvid"]])

    def test_stop_at_last_page_and_keep_platform_order(self):
        self.pages = {1: [video(3), video(1)], 2: [video(3), video(2)]}
        data = self.search(scan_pages=5)
        self.assertEqual(data["scanned_pages"], 2)
        self.assertEqual([r["bvid"] for r in data["results"]],
                         [video(i)["bvid"] for i in (3, 1, 2)])

    def test_like_rate_uses_views_not_raw_like_count(self):
        self.pages[1] = [video(1, play=10000, like=90), video(2, play=100, like=10),
                         video(3, play=500, like=0)]
        rows = self.search("like_rate")["results"]
        self.assertEqual([r["like_rate"] for r in rows], [0.1, 0.009, 0.0])

    def test_undefined_rates_are_not_ranked(self):
        for metric in ("like_rate", "favorite_rate"):
            with self.subTest(metric=metric):
                no_views = video(1)
                del no_views["play"]
                self.pages[1] = [no_views, video(2, play=0), video(3)]
                rows = self.search(metric)["results"]
                self.assertEqual([r["bvid"] for r in rows], [video(3)["bvid"]])

    def test_publication_range_covers_both_whole_days_in_beijing(self):
        self.pages[1] = [video(i, pubdate=MIDNIGHT + seconds)
                         for i, seconds in enumerate((-1, 0, 172799, 172800), 1)]
        rows = self.search(published_from="2026-01-31", published_to="2026-02-01")["results"]
        self.assertEqual([r["bvid"] for r in rows], [video(2)["bvid"], video(3)["bvid"]])

    def test_relative_dates_filter_out_old_posts(self):
        now = int(datetime.now(BEIJING).timestamp())
        self.pages[1] = [video(i, pubdate=now - days * 86400)
                         for i, days in enumerate((0, 15, 100, 300), 1)]
        for options, count in [({"recent_days": 7}, 1), ({"recent_days": 30}, 2),
                               ({"recent_months": 6}, 3)]:
            with self.subTest(options=options):
                rows = self.search(**options)["results"]
                self.assertEqual([r["bvid"] for r in rows],
                                 [video(i)["bvid"] for i in range(1, count + 1)])

    def test_duration_bounds_and_unknown_duration(self):
        self.pages[1] = [video(i, duration=d) for i, d in enumerate(
            ("9:59", "10:0", "1:00:00", "1:00:01", "--"), 1)]
        rows = self.search(min_duration_seconds=600, max_duration_seconds=3600)["results"]
        self.assertEqual([r["duration_seconds"] for r in rows], [600, 3600])

    def test_invalid_intervals_are_rejected_before_search(self):
        for options in [dict(published_from="2026-02-29"),
                        dict(published_from="2026-12-01", published_to="2026-11-30"),
                        dict(min_duration_seconds=610, max_duration_seconds=600)]:
            with self.subTest(options=options), self.assertRaises(w.Problem):
                self.search(**options)
        self.client.api.assert_not_called()

    def test_article_click_sorts_visible_candidates_before_cutoff(self):
        self.pages[1] = [dict(id=1, title="一", view=1), dict(id=2, title="二", view=20)]
        self.client.api.side_effect = lambda *a, **kw: dict(numPages=1, result=self.pages[1])
        result = self.client.search("摄影", 1, 1, "articles", "click")
        self.assertEqual(result["results"][0]["cvid"], "cv2")
        self.assertEqual(result["ranking_scope"], "candidates")


class SubmissionSearch(unittest.TestCase):
    def setUp(self):
        self.client = w.Client()
        self.client.open = MagicMock()
        self.client.wbi_images = {"img_url": "a"*32+".png", "sub_url": "b"*32+".png"}
        self.rows = [self.submission(1), self.submission(2, play=900),
                     self.submission(3, mid=222), self.submission(4, play=2000)]
        self.client.api = Mock(side_effect=self.api)

    def submission(self, n, **kwargs):
        row = video(n, **kwargs)
        row["length"] = row.pop("duration")
        row["created"] = row.pop("pubdate")
        del row["like"], row["favorites"]
        return row

    def api(self, endpoint, **params):
        if endpoint == "space/wbi/arc/search":
            return dict(page=dict(pn=params["pn"], ps=20, count=len(self.rows)), list=dict(vlist=self.rows))
        self.assertEqual(endpoint, "web-interface/view")
        return dict(bvid=params["bvid"], stat=dict(like=100, favorite=150), private="discard")

    def test_scoped_search_does_not_leak_or_scan_global_pages(self):
        data = self.client.search("", 1, 5, "videos", "click", uploader_uid=123, scan_pages=3)
        self.assertEqual(len(data["results"]), 3)
        self.assertTrue(all(r["uid"] == 123 for r in data["results"]))
        self.assertTrue(all(r["published_at"].startswith("2026-01-31") for r in data["results"]))
        self.assertTrue(all(r["duration_seconds"] == 601 for r in data["results"]))
        self.assertEqual(self.client.api.call_count, 1)
        params = self.client.api.call_args.kwargs
        self.assertEqual((params["mid"], params["keyword"], params["order"]), (123, "", "click"))
        self.assertNotIn("w_rid", json.dumps(data))
        self.assertNotIn("private", json.dumps(data))
        self.assertIsNone(data["next_page"])

    def test_filter_before_detail_and_rank_before_limit(self):
        self.rows.append(self.rows[0])
        data = self.client.search("含 空格", 1, 1, "videos", "like_rate", uploader_uid=123, min_views=1000)
        self.assertEqual(data["source_order"], "pubdate")
        self.assertEqual(data["matched_count"], 2)
        self.assertEqual(data["missing_metrics"], 0)
        self.assertEqual(data["duplicates_removed"], 1)
        self.assertEqual(data["results"][0]["like_rate"], 0.1)
        self.assertEqual(self.client.api.call_count, 3)
        self.assertEqual(self.client.api.call_args_list[0].kwargs["keyword"], "含 空格")
        self.assertNotIn("private", json.dumps(data))

    def test_missing_up_likes_enriched_even_for_non_ratio_order(self):
        data = self.client.search("", 1, 5, "videos", "pubdate", uploader_uid=123,
                                  min_views=1000, min_likes=101)
        self.assertEqual(self.client.api.call_count, 3)
        self.assertEqual(data["results"], [])
        self.assertEqual(data["missing_metrics"], 0)
        self.assertEqual(self.client.search("", 1, 5, "videos", "pubdate", uploader_uid=123,
                                           min_views=1000, min_likes=100)["matched_count"], 2)

    def test_missing_details_not_ranked_as_zero(self):
        self.client.api.side_effect = [self.api("space/wbi/arc/search", pn=1),
                                       dict(bvid=video(1)["bvid"], stat=dict(favorite=0)), TimeoutError()]
        data = self.client.search("", 1, 10, "videos", "favorite_rate", uploader_uid=123)
        self.assertEqual(data["missing_metrics"], 2)
        self.assertIn("warning", data)
        self.assertEqual([row["favorite_rate"] for row in data["results"]], [0])
        self.assertEqual(self.client.api.call_count, 3)

    def test_conflicting_parameters(self):
        for kind, options in [("users", dict(min_views=0)), ("articles", dict(uploader_uid=123)),
                              ("videos", dict(scan_pages=6)), ("videos", dict(uploader_uid=0)),
                              ("videos", dict(recent_days=30, recent_months=6)),
                              ("videos", dict(recent_days=1, published_to="2026-12-14"))]:
            with self.assertRaises(w.Problem):
                self.client.search("测试", 1, 5, kind, "totalrank", **options)
        self.client.open.assert_not_called()
        self.client.api.assert_not_called()

    def test_calendar_boundaries(self):
        today = w.date(2024, 8, 31)
        self.assertEqual(w.publication_window(None, None, None, 6, today), (w.date(2024, 2, 29), today))
        self.assertEqual(w.publication_window(None, None, 7, None, today), (w.date(2024, 8, 25), today))

    def test_home_redirect_is_never_followed(self):
        self.client.open.side_effect = w.error.HTTPError("", 302, "", {"Location": "https://other.example"}, None)
        self.client.search("摄影", 1, 5, "videos", "pubdate", uploader_uid=123)
        self.client.open.assert_called_once_with(w.HOME)


class ConcurrentSearch(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(w, "public_landing", return_value=True))

    def test_public_pages_consumed_in_order_even_when_last_finishes_first(self):
        from threading import Event
        client = w.Client()
        client.mid = 123
        client.open = MagicMock()
        done = Event()
        seen = []

        def api(c, endpoint, **kw):
            page = kw["page"]
            if page == 2:
                self.assertTrue(done.wait(timeout=3))
            if page == 3:
                self.assertIsNot(c.jar, client.jar)
            seen.append(page)
            if page == 3:
                done.set()
            return dict(numPages=3, page=page, result=[video(page), video(1, play=page)])

        with patch.object(w.Client, "api", api):
            result = client.search("摄影", 1, 5, "videos", "totalrank", scan_pages=5)
        self.assertEqual(seen, [1, 3, 2])
        self.assertEqual(result["scanned_pages"], 3)
        self.assertEqual(result["duplicates_removed"], 3)
        self.assertEqual([v["bvid"] for v in result["results"]], [video(i)["bvid"] for i in range(1, 4)])
        self.assertEqual(result["results"][0]["views"], 1000)

    def test_invalid_page_in_background_does_not_produce_ranking(self):
        client = w.Client()
        client.mid = 123
        client.open = MagicMock()
        def api(c, endpoint, **kw):
            return dict(numPages=3, page=min(kw["page"], 2), result=[video(kw["page"])])
        with patch.object(w.Client, "api", api), self.assertRaisesRegex(w.Problem, "页码"):
            client.search("摄影", 1, 10, "videos", "like_rate", scan_pages=3)

    def test_uploader_pages_stay_serial_and_bounded(self):
        client = w.Client()
        client.mid = 123
        client.search_home = Mock()
        client.submissions = Mock(side_effect=[([video(1)], 2), ([video(2)], 2)])
        client.fork = Mock(side_effect=AssertionError)
        result = client.search("", 1, 10, "videos", "pubdate", scan_pages=5, uploader_uid=123)
        self.assertEqual(result["scanned_pages"], 2)
        self.assertEqual(client.submissions.call_count, 2)
        client.search_home.assert_called_once()
