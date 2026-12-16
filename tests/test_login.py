"""Isolated QR tests. No real accounts, terminal display or network access."""
from email.message import Message
from io import StringIO
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from bilibili_mcp_pro import login


def response(data, cookies=(), status=200):
    obj = MagicMock(status=status)
    obj.read.return_value = json.dumps({"code": 0, "data": data}).encode()
    obj.headers = Message()
    for cookie in cookies:
        obj.headers.add_header("Set-Cookie", cookie)
    return obj


class LoginTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.file = Path(temp.name) / "state" / "session"
        self.guard = login.AccountGuard(Path(temp.name).resolve() / "media")
        self.guard.ANY_GAP = self.guard.API_GAP = 0
        self.factory = self.enterContext(patch.object(login, "AccountGuard", return_value=self.guard))
        self.key = secrets.token_hex(12)
        self.value = secrets.token_hex(16)
        self.url = "https://account.bilibili.com/scan?key=" + self.key
        self.generation = response(dict(url=self.url, qrcode_key=self.key))
        self.success = response(dict(code=0, refresh_token="discard"),
                                ("other=discard", f"SESSDATA={self.value}; Secure; HttpOnly"))
        self.out = StringIO()
        self.out.isatty = lambda: True
        self.tty = MagicMock()
        self.tty.isatty.return_value = True
        self.stack(patch.dict(os.environ, TERM="xterm"))
        self.stack(patch.object(login.sys, "stdin", self.tty))
        self.stack(patch.object(login.sys, "stdout", self.out))
        self.stack(patch.object(login.sys, "stderr", self.out))
        self.stack(patch.object(login.shutil, "get_terminal_size", return_value=(100, 60)))
        self.stack(patch.object(login.time, "sleep"))
        self.connect = self.stack(patch.object(login, "HTTPSConnection"))
        self.conn = self.connect.return_value
        self.addCleanup(self.check_private)

    def stack(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def check_private(self):
        for value in [self.value, self.key, "https://", "discard", "SESSDATA"]:
            self.assertNotIn(value, self.out.getvalue())
        self.assertFalse(list(self.file.parent.glob(".login-*")))

    def existing(self):
        self.file.parent.mkdir(mode=0o700)
        self.file.write_text("old")

    def test_risk_stops_login_across_clients(self):
        self.conn.getresponse.return_value = response({}, status=429)
        self.assertNotEqual(login.run(self.file), 0)
        self.assertTrue(self.guard.status()["paused"])
        self.assertEqual(self.guard.status()["last_code"], 429)
        self.connect.reset_mock()
        self.assertNotEqual(login.run(self.file), 0)
        self.connect.assert_not_called()
        self.assertFalse(self.file.exists())

    def test_pending_confirm_then_verified(self):
        self.conn.getresponse.side_effect = [
            self.generation, response(dict(code=86101)), response(dict(code=86090)),
            self.success, response(dict(isLogin=True))]
        self.assertEqual(login.run(self.file), 0)
        self.assertIn("\033[?1049l", self.out.getvalue())
        self.assertEqual([c.args[0] for c in self.connect.call_args_list],
                         ["passport.bilibili.com"] * 4 + ["api.bilibili.com"])
        calls = self.conn.request.call_args_list
        self.assertTrue(all("Cookie" not in c.kwargs["headers"] for c in calls[:-1]))
        self.assertEqual(calls[-1].kwargs["headers"]["Cookie"], "SESSDATA=" + self.value)
        self.assertEqual(self.file.read_text(), "SESSDATA=" + self.value + "\n")
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)

    def test_noninteractive_refuses_before_network(self):
        self.tty.isatty.return_value = False
        self.assertNotEqual(login.run(self.file), 0)
        self.tty.isatty.return_value = True
        self.out.isatty = lambda: False
        self.assertNotEqual(login.run(self.file), 0)
        self.connect.assert_not_called()
        self.assertFalse(self.file.exists())

    def test_existing_requires_flag_and_confirmation(self):
        self.existing()
        with patch("builtins.input", return_value="no") as prompt:
            self.assertNotEqual(login.run(self.file), 0)
            prompt.assert_not_called()
            self.assertNotEqual(login.run(self.file, replace=True), 0)
        self.connect.assert_not_called()
        self.assertEqual(self.file.read_text(), "old")

    def test_replacement_rechecks_login(self):
        self.existing()
        with patch("builtins.input", return_value="yes"):
            for approved in (False, True):
                self.conn.getresponse.side_effect = [self.generation, self.success, response(dict(isLogin=approved))]
                self.assertEqual(login.run(self.file, replace=True) == 0, approved)
                self.assertEqual(self.file.read_text(), "SESSDATA=" + self.value + "\n" if approved else "old")

    def test_failures_do_not_disclose_or_save(self):
        for replies in [
            [response({}, status=302)],
            [response(dict(url="https://account.bilibili.com.example/scan", qrcode_key=self.key))],
            [self.generation, response(dict(code=86038))],
            [self.generation, response(dict(code=0))],
            [self.generation, response(dict(code=0), ["SESSDATA=x", "SESSDATA=y"])],
            [self.generation, OSError(self.url)],
            [self.generation, KeyboardInterrupt()],
        ]:
            self.conn.getresponse.side_effect = replies
            self.assertNotEqual(login.run(self.file), 0)
            self.assertFalse(self.file.exists())
        self.assertEqual(self.conn.getresponse.call_count, 12)

    def test_concurrent_writes_respected(self):
        def race():
            self.file.write_text("concurrent")
            return self.value
        with patch.object(login, "_scan", side_effect=race):
            self.assertNotEqual(login.run(self.file), 0)
            self.assertEqual(self.file.read_text(), "concurrent")
            self.file.write_text("old")
            with patch("builtins.input", return_value="yes"):
                self.assertNotEqual(login.run(self.file, replace=True), 0)
            self.assertEqual(self.file.read_text(), "concurrent")

    def test_timeout_and_small_terminal(self):
        self.conn.getresponse.return_value = self.generation
        with patch.object(login, "time") as clock:
            clock.monotonic.side_effect = [0, 181]
            self.assertNotEqual(login.run(self.file), 0)
        with patch.object(login.shutil, "get_terminal_size", return_value=(30, 4)):
            self.assertNotEqual(login.run(self.file), 0)
            self.assertIn("放大", self.out.getvalue())
        self.assertEqual(self.conn.getresponse.call_count, 2)
        self.assertFalse(self.file.exists())

    def test_refuse_symlink(self):
        self.file.parent.mkdir(mode=0o700)
        self.file.symlink_to(self.file.parent / "other")
        self.assertNotEqual(login.run(self.file, replace=True), 0)
        self.connect.assert_not_called()
        self.assertTrue(self.file.is_symlink())
