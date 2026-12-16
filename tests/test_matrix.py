"""Cross-product checks for task identity and repeatable differential search tests."""
from itertools import chain, product
import random
import re
import unittest
from unittest.mock import patch

from test_search import video
from bilibili_mcp_pro import worker as w


class RequestMatrix(unittest.TestCase):
    def test_valid_specs_roundtrip_without_collisions(self):
        # Cover representable requests, independent of any single uploader's catalog.
        seen = {}
        task_pattern = re.compile(w.TASK)
        for height, codec, dynamic, fps, policy, mode, quality in product(
                (None, "auto", *w.QUALITY), ("auto", *w.CODECS.values()),
                ("auto", "sdr", *w.RANGES.values()), (None, *w.FRAME_RATES),
                (None, "strict", "allow_lower"), ("av", "video", "audio"), (None, *w.TIERS, *w.RANGES)):
            try:
                spec = w.DownloadSpec(height, codec, dynamic_range=dynamic, fps=fps,
                                      quality_policy=policy, content=mode, quality_id=quality)
            except w.Problem:
                self.assertEqual(mode, "audio")
                self.assertTrue(height not in (None, "auto") or codec != "auto" or dynamic != "auto"
                                or fps or quality or policy)
                continue
            task = "BV0000000001-p9999" + spec.task_suffix()
            self.assertIsNotNone(task_pattern.fullmatch(task))
            fields = spec.fields()
            self.assertEqual(seen.setdefault(task, fields), fields, task)
            self.assertEqual(w.task_spec(task, fields).fields(), fields)
        self.assertGreaterEqual(len(seen), 43025)

    def test_mixed_search_conditions_against_independent_reference(self):
        self.enterContext(patch.object(w, "public_landing", return_value=True))
        rng = random.Random(34451)
        client = w.Client()

        def api(c, endpoint, **kw):
            n = kw["page"]
            return dict(page=n, numPages=len(pages), result=pages[n-1])

        with patch.object(w.Client, "api", api), patch.object(w.Client, "search_home", lambda self: None), \
                patch.object(w.Client, "open", side_effect=AssertionError):
            for k in range(100):
                pages = [[video(rng.randrange(80), play=rng.choice([0, None, rng.randrange(100, 20000)]),
                                favorites=rng.choice([None, rng.randrange(300)]), like=rng.choice([None, rng.randrange(2000)]),
                                duration=rng.choice(["01:02:03", "5:00", "00:60", "10:01"]))
                          for _ in range(20)] for _ in range(1 + k % 5)]
                floor = [None, 0, 50, 1001][k % 4]
                opts = dict(page=1, order=["like_rate", "favorite_rate", "totalrank"][k % 3],
                            keyword="示例", kind="videos", scan_pages=5, limit=10,
                            min_duration_seconds=600, min_views=100, min_likes=floor)
                client.mid = None
                serial = client.search(**opts)
                client.mid = 42
                result = client.search(**opts)
                self.assertEqual(serial, result)
                first = {}
                for row in chain(*pages):
                    first.setdefault(row["bvid"], row)
                rows = [r for r in first.values() if r["play"] and r["duration"] in ("01:02:03", "10:01")
                        and (floor is None or r["like"] is not None and r["like"] >= floor)]
                if k % 3 != 2:
                    key = ["like", "favorites"][k % 3]
                    rows = sorted([r for r in rows if r[key] is not None],
                                  key=lambda r: (r[key]/r["play"], r["play"]), reverse=True)
                self.assertEqual(result["scanned_pages"], len(pages))
                self.assertEqual(result["matched_count"], len(rows))
                self.assertEqual([i["bvid"] for i in result["results"]], [i["bvid"] for i in rows[:10]])
