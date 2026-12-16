"""Offline tests for Bilibili article discovery, parsing and publication."""
import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from bilibili_mcp_pro import worker as w

CV = "cv123"
OPUS = w.HOME + "opus/789"
PIC = "https://i0.hdslb.com/bfs/article/abc.png"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")


def article(content):
    return dict(id=123, title="标题", author=dict(name="作者"), content=content)


class Articles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        patcher = patch.object(w, "ROOT", self.base)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = w.Client()
        self.client.api = MagicMock(return_value=article(f'<p>首行</p><img data-src="{PIC[6:]}"><p>末尾</p>'))

    def test_id_and_share(self):
        for text in ["CV123", "专栏 " + w.HOME + "read/cv123/?share=1", "m.bilibili.com/read/mobile?id=123"]:
            self.assertEqual(self.client.article_id(text), CV)
        self.client.open = MagicMock(side_effect=HTTPError("", 302, "", {"Location": w.HOME+"read/cv123"}, None))
        self.assertEqual(self.client.article_id("https://b23.tv/abc"), CV)
        for text in ["https://others.example/read/cv123", "cv0", "file:///read/cv123",
                     w.HOME+"read/mobile?id=123&id=124", "cv123/../another", w.HOME+"read/rl123"]:
            with self.assertRaises(w.Problem):
                self.client.article_id(text)
        self.client.open.assert_called_once()

    def test_only_public_article_opus(self):
        basic = dict(comment_id_str="123", comment_type=12)
        state = dict(detail=dict(id_str="789", basic=basic))
        with patch.object(w, "public_bytes") as read:
            for key, value in [(None, None), ("comment_type", 11), ("is_only_fans", True),
                               ("comment_id_str", "../x")]:
                state["detail"]["basic"] = dict(basic, **({key:value} if key else {}))
                read.return_value = ("window.__INITIAL_STATE__=" + json.dumps(state) + ";ignored").encode()
                if key:
                    with self.assertRaises(w.Problem):
                        self.client.article_id(OPUS)
                else:
                    self.assertEqual(self.client.article_id(OPUS), CV)

    def test_search_whitelist(self):
        self.client.open = MagicMock()
        self.client.api.return_value = dict(result=[dict(id=123, title="<em>文章</em>", view=4, extra="hidden")])
        data = self.client.search("文章", 1, 3, "articles", "click")
        self.assertEqual(data["results"], [dict(cvid=CV, title="文章", views=4, url=w.HOME+"read/cv123")])
        self.assertEqual(self.client.api.call_args.kwargs["search_type"], "article")

    def test_login_required(self):
        self.client.login = MagicMock(return_value=w.login_result("invalid"))
        with patch.object(w, "Client", return_value=self.client):
            result = w.dispatch(dict(op="article_download", article=CV, allow_guest=True))
        self.assertIn("error", result)
        self.client.api.assert_not_called()

    def test_reject_restricted_or_empty(self):
        for flag in ("private_pub", "is_only_fans", "is_preview", "is_pay"):
            self.client.api.return_value = dict(article("text"), **{flag: 1})
            with self.assertRaises(w.Problem):
                self.client.article(CV)
        self.client.api.return_value = article("<script>text</script>")
        with self.assertRaises(w.Problem):
            self.client.article(CV)

    def test_image_hosts_and_incomplete_response(self):
        with patch.object(w.request, "build_opener") as builder:
            for url in ["file:///tmp/file", w.API+"test", "https://x.test/", PIC+"?key=1",
                        PIC+"/../x", PIC.replace("i0", "admin@i0"), PIC.replace("/bfs/", "/other/")]:
                with self.assertRaises(w.Problem):
                    w.public_bytes(url, 1024)
            builder.assert_not_called()
            response = builder.return_value.open.return_value.__enter__.return_value
            response.headers = {"Content-Length": "12"}
            response.read.return_value = b"x"
            with self.assertRaises(w.Problem):
                w.public_bytes(PIC, 1024)
            self.assertTrue(any(isinstance(x, w.NoRedirect) for x in builder.call_args.args))
            self.assertFalse(any(isinstance(x, w.request.HTTPCookieProcessor) for x in builder.call_args.args))

    def test_archive_links_status_and_reuse(self):
        folder = self.base / CV
        folder.mkdir()
        info, body = self.client.article(CV)
        self.assertEqual(body.images, [PIC])
        with patch.object(w, "public_bytes", return_value=PNG):
            result = w.archive_article(folder, info, body, True)
        w.record(folder, info, "completed", **result)
        md = (folder / "article/article.md").read_text()
        self.assertLess(md.index("首行"), md.index("(0001.png)"))
        self.assertLess(md.index("(0001.png)"), md.index("末尾"))
        self.assertNotIn("hdslb", md)
        self.assertEqual(w.status(CV)["saved_images"], 1)
        self.assertTrue(w.article_job(self.client, CV, True)["existing"])
        self.client.api.assert_called_once()
        (folder / "article/0001.png").write_bytes(b"x")
        self.assertEqual(w.status(CV)["state"], "file_changed")
        self.assertNotIn("path", w.status(CV))

    def test_text_only_sanitizes_untrusted_markup(self):
        self.client.api.return_value = article(
            '<script>hidden</script><style>hidden</style><p>&lt;iframe&gt; ![x](https://test)</p><img src="other">')
        info, body = self.client.article(CV)
        with patch.object(w, "public_bytes") as read:
            result = w.archive_article(self.base, info, body, False)
            read.assert_not_called()
        md = (self.base / "article/article.md").read_text()
        for value in ("hidden", "<iframe>", "![x]", "<img"):
            self.assertNotIn(value, md)
        self.assertEqual(result["saved_images"], 0)
        with patch.object(w, "start_job", return_value=1):
            job = w.article_job(self.client, CV, False)
        self.assertEqual(job["task_id"], "cv123-text")
        self.assertEqual(w.status("cv123-text")["state"], "interrupted")

    def test_invalid_image_never_published(self):
        info, body = self.client.article(CV)
        with patch.object(w, "public_bytes", return_value=PNG[:-8]):
            with self.assertRaises(w.Problem):
                w.archive_article(self.base, info, body, True)
        self.assertEqual(list(self.base.iterdir()), [])

    def test_article_directory_symlink(self):
        folder = self.base / CV
        folder.mkdir()
        (folder/"article").symlink_to(self.base)
        self.assertFalse(w.article_intact(folder, 0, 1))
        with self.assertRaises(w.Problem):
            w.article_job(self.client, CV, True)
        self.client.api.assert_not_called()
