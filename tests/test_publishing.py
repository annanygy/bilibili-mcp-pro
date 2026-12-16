"""Offline release metadata checks. No repository credentials required."""
import unittest

from scripts.prepare_release import FIRST, assets, resolve


class PublishingTests(unittest.TestCase):
    tag = "v0.2.0a1"
    release = dict(tag_name=tag, draft=False, prerelease=True, published_at="2026-12-16",
                   assets=[dict(name=k, digest="sha256:" + v) for k, v in FIRST.items()])

    def test_release_pair(self):
        self.assertEqual(len(assets(self.release, self.tag)), 2)
        for files in ([], self.release["assets"][:1],
                      [dict(a, digest="changed") for a in self.release["assets"]]):
            with self.subTest(files=files), self.assertRaises(SystemExit):
                assets(dict(self.release, assets=files), self.tag)

    def test_metadata(self):
        for bad in [dict(draft=True), dict(prerelease=False), dict(published_at=None),
                    dict(tag_name="v0.2.0a2")]:
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                assets(self.release | bad, self.tag)

    def test_future_build(self):
        for version, preview in [("v1.0.0", False), ("v1.0.0rc1", True)]:
            release = dict(self.release, tag_name=version, assets=[], prerelease=preview)
            self.assertEqual(assets(release, version), {})
            with self.assertRaises(SystemExit):
                assets(dict(release, assets=self.release["assets"]), version)

    def test_invalid_tags(self):
        for tag in ["main", "v1.0.0\n", "v1.2.3/bad", "--tags", "v0.0.1rc"]:
            with self.subTest(tag=tag), self.assertRaises(SystemExit):
                resolve(tag)
