"""Exercise the stdlib HTTP parser and cookie policy on scripted offline sockets."""
from concurrent.futures import ThreadPoolExecutor
import gzip
import http.client
import io
import ssl
import threading
import unittest
from unittest.mock import patch

from bilibili_mcp_pro import worker


class Wire:
    def __init__(self, script):
        self.script = script
        self.closed = False
        self.calls = []
        self.accept_gzip = []

    def sendall(self, data):
        if self.closed:
            raise AssertionError("closed socket reused")
        self.calls.append(b"Cookie: " in data)
        self.accept_gzip.append(b"accept-encoding: gzip\r\n" in data.lower())
        if isinstance(self.script[0], Exception):
            raise self.script.pop(0)

    def makefile(self, *args):
        return io.BytesIO(self.script.pop(0))

    def close(self):
        self.closed = True


def packet(body=b"ok", headers=b"", status=b"200 OK"):
    return (b"HTTP/1.1 " + status + b"\r\n" + headers + b"Content-Length: "
            + str(len(body)).encode() + b"\r\n\r\n" + body)


class Keepalive(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(worker, _api_pool=worker._ApiPool(), _api_local=threading.local()))
        self.client = worker.Client()
        self.req = worker.request.Request(worker.API + "web-interface/nav?build=0")
        self.sockets = []
        self.script = []
        self.contexts = []

        def connect(conn):
            self.assertEqual((conn.host, conn.port, conn.timeout), (worker.SESSION_HOST, 443, 9))
            self.assertTrue(conn._context.check_hostname)
            self.assertEqual(conn._context.verify_mode, ssl.CERT_REQUIRED)
            self.contexts.append(conn._context)
            conn.sock = Wire(self.script)
            self.sockets.append(conn.sock)

        intercept = patch.object(http.client.HTTPSConnection, "connect", connect)
        intercept.start()
        self.addCleanup(intercept.stop)
        self.addCleanup(worker.api_close_idle)
        self.addCleanup(worker.api_close)

    def read(self, client=None, req=None):
        with worker.api_open(client or self.client, req or self.req) as r:
            return r.read(1024)

    def test_single_transport_different_clients_and_binary(self):
        self.script.extend([packet(headers=b"Set-Cookie: test=1; Path=/x/; Secure\r\n"),
                            packet(b'{"code":0}'), packet(b"\x00\xff")])
        # The caller can leave bytes unread without corrupting the next response.
        with worker.api_open(self.client, self.req) as r:
            self.assertEqual(r.headers["Content-Length"], "2")
            self.assertEqual(r.read(1), b"o")
        self.assertEqual(self.read(), b'{"code":0}')
        self.assertEqual(self.read(worker.Client(), worker.request.Request(
            worker.API + "v2/dm/web/seg.so?type=1")), b"\x00\xff")
        self.assertEqual(len(self.sockets), 1)
        self.assertEqual(self.sockets[0].calls, [False, True, False])
        self.assertFalse(self.req.has_header("Cookie"))

    def test_stale_once_only(self):
        self.script.extend([packet(), b"", packet(), b"", b"", packet()])
        self.assertEqual(self.read(), b"ok")
        self.assertEqual(self.read(), b"ok")
        self.assertTrue(self.sockets[0].closed)
        with self.assertRaises(OSError):
            self.read()
        self.assertEqual(len(self.sockets), 3)
        self.assertEqual(len(self.script), 1)
        self.assertTrue(all(s.closed for s in self.sockets))

    def test_timeout_refusal_and_malformed_are_not_retried(self):
        for denied in (TimeoutError(), packet(status=b"302 Moved"), packet(status=b"429 Limited"),
                       b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\n{}",
                       b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n9\r\n{}",
                       packet(b"large")):
            with self.subTest(denied=type(denied)), patch.object(worker, "_API_LIMIT", 4):
                self.script.extend([packet(), denied])
                self.assertEqual(self.read(), b"ok")
                with self.assertRaises(OSError):
                    self.read()
                self.assertTrue(self.sockets[-1].closed)
                self.assertFalse(self.script)

    def test_no_post_redirect_or_wrong_host(self):
        for url in ("http://api.bilibili.com/x/test", "https://other.example/x/test", worker.HOME,
                    worker.API + "../test", worker.API + "%2e%2e", worker.API + "foo#bar"):
            with self.assertRaises(worker.Problem):
                self.read(req=worker.request.Request(url))
        with self.assertRaises(worker.Problem):
            self.read(req=worker.request.Request(worker.API + "test", data=b""))
        self.assertFalse(self.sockets)

    def test_server_close_idle_and_thread_isolation(self):
        self.script.extend([packet(headers=b"Connection: close\r\n"), packet(), packet(), packet(), packet()])
        self.read()
        self.assertTrue(self.sockets[0].closed)
        self.read()
        worker._api_local.last_used -= 31
        self.read()
        self.assertTrue(self.sockets[1].closed)
        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(self.read).result()
            executor.submit(worker.api_close).result()
        self.read()
        self.assertEqual(len(self.sockets), 4)
        self.assertFalse(self.sockets[2].closed)
        self.assertTrue(self.sockets[3].closed)
        worker.api_close()
        self.assertTrue(self.sockets[2].closed)

    def short_worker(self, client=None, barrier=None):
        try:
            result = self.read(client)
            if barrier:
                barrier.wait(timeout=5)
            return result
        finally:
            worker.api_release()

    def test_handoff_reuses_transport_not_session(self):
        self.script.extend([packet(headers=b"Set-Cookie: test=1; Path=/x/; Secure\r\n"),
                            packet(), packet(), packet()])
        self.read()
        for client in (self.client, worker.Client()):
            with ThreadPoolExecutor(max_workers=1) as executor:
                self.assertEqual(executor.submit(self.short_worker, client).result(), b"ok")
        self.read()
        self.assertEqual(len(self.sockets), 2)
        self.assertEqual(self.sockets[0].calls, [False, True])
        self.assertEqual(self.sockets[1].calls, [True, False])
        self.assertIs(self.contexts[0], self.contexts[1])
        worker.api_close()
        self.assertFalse(self.sockets[1].closed)
        worker.api_close_idle()
        self.assertTrue(self.sockets[1].closed)

    def test_pool_capacity_and_idle_expiry(self):
        self.script.extend([packet()] * 5)
        barrier = threading.Barrier(4)
        with ThreadPoolExecutor(max_workers=4) as executor:
            jobs = [executor.submit(self.short_worker, worker.Client(), barrier) for _ in range(4)]
            for job in jobs:
                self.assertEqual(job.result(), b"ok")
        self.assertEqual(len(self.sockets), 4)
        self.assertEqual(sum(not sock.closed for sock in self.sockets), 3)
        self.assertEqual(len(set(self.contexts)), 1)
        clock = worker.time
        with patch.object(clock, "monotonic", return_value=clock.monotonic() + 31):
            self.assertEqual(self.read(), b"ok")
        self.assertEqual(len(self.sockets), 5)
        self.assertTrue(all(sock.closed for sock in self.sockets[:-1]))

    def test_stale_retry_bypasses_other_idle_connections(self):
        self.script.extend([packet(), packet(), b"", packet()])
        barrier = threading.Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            jobs = [executor.submit(self.short_worker, worker.Client(), barrier) for _ in range(2)]
            for job in jobs:
                job.result()
        self.assertEqual(self.read(), b"ok")
        self.assertEqual(len(self.sockets), 3)
        self.assertEqual(sum(sock.closed for sock in self.sockets), 1)
        self.assertEqual(len(worker._api_pool.idle), 1)

    def test_gzip_json_and_chunked_binary(self):
        body = b'{"ok":true}'
        binary = b"\x00\x08\xff" * 100
        compressed = gzip.compress(binary)
        chunks = (b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nTransfer-Encoding: chunked\r\n\r\n"
                  + b"%x\r\n" % len(compressed) + compressed + b"\r\n0\r\n\r\n")
        self.script.extend([packet(gzip.compress(body), b"Content-Encoding: GZip\r\n"), chunks])
        with patch.object(worker, "_API_LIMIT", len(binary)):
            for data, path in ((body, "web-interface/view"), (binary, "v2/dm/web/seg.so")):
                req = worker.request.Request(worker.API + path)
                with worker.api_open(self.client, req) as response:
                    self.assertEqual(response.read(4096), data)
                    self.assertEqual(response.headers["Content-Length"], str(len(data)))
                    self.assertNotIn("Transfer-Encoding", response.headers)
                    self.assertNotIn("Content-Encoding", response.headers)
        self.assertEqual(len(self.sockets), 1)
        self.assertEqual(self.sockets[0].accept_gzip, [True, True])

    def test_malformed_or_oversize_never_returns_socket(self):
        payload = gzip.compress(b"hello")
        header = b"Content-Encoding: gzip\r\n"
        corrupt = payload[:-8] + bytes([payload[-8] ^ 1]) + payload[-7:]
        for body in (payload[:-2], corrupt, payload + b"extra",
                     gzip.compress(b"0" * 65), gzip.compress(bytes(range(64)))):
            with self.subTest(size=len(body)), patch.object(worker, "_API_LIMIT", 64):
                self.script.append(packet(body, header))
                with self.assertRaises(OSError):
                    self.short_worker()
                self.assertTrue(self.sockets[-1].closed)
                self.assertFalse(worker._api_pool.idle)
        for forbidden in (b"Content-Encoding: br\r\n", header + header,
                          b"Content-Length: 2\r\n", b"Transfer-Encoding: chunked\r\n"):
            self.script.append(packet(payload, forbidden))
            with self.assertRaises(OSError):
                self.read()
            self.assertTrue(self.sockets[-1].closed)


class AnonymousHosts(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(worker, _api_pool=worker._ApiPool(), _api_local=threading.local()))
        self.sockets = []
        self.script = []

        def connect(conn):
            self.assertTrue(conn._context.check_hostname)
            self.assertEqual(conn._context.verify_mode, ssl.CERT_REQUIRED)
            conn.sock = Wire(self.script)
            self.sockets.append((conn.host, conn.sock))

        intercept = patch.object(http.client.HTTPSConnection, "connect", connect)
        intercept.start()
        self.addCleanup(intercept.stop)

    def test_landing_socket_has_no_credentials_and_never_follows_redirects(self):
        self.script.extend([packet(b"", headers=b"Set-Cookie: example=1; Secure; Path=/\r\n"),
                            packet(b"", headers=b"Location: https://other.example/\r\n", status=b"302 Found"),
                            packet(b"", status=b"405 Method Not Allowed")])
        c = worker.Client()
        self.assertTrue(worker.public_landing(c))
        self.assertEqual([entry.name for entry in c.jar], ["example"])
        self.assertTrue(worker.public_landing(c))
        self.assertFalse(worker.public_landing(c))
        self.assertEqual([h for h, _ in self.sockets], ["www.bilibili.com"])
        self.assertEqual(self.sockets[0][1].calls, [False] * 3)

    def test_separate_hosts_reuse_only_matching_cdn_socket(self):
        blob = b'{"body":[{"content":"caption"}]}'
        self.script.extend([packet(b""), packet(blob), packet(blob), packet(blob)])
        worker.public_landing(worker.Client())
        for host in ("i0.hdslb.com", "i0.hdslb.com", "i1.hdslb.com"):
            result = worker._subtitle_body(f"https://{host}/test")
            self.assertEqual(result, [dict(content="caption")])
        self.assertEqual([h for h, _ in self.sockets], ["www.bilibili.com", "i0.hdslb.com", "i1.hdslb.com"])
        self.assertTrue(self.sockets[1][1].closed)
        self.assertFalse(any(sent for _, sock in self.sockets for sent in sock.calls))
        with self.assertRaises(worker.Problem):
            worker.subtitle_bytes("https://i0.hdslb.com.invalid/a")

    def test_invalid_cdn_body_and_denial_close_socket(self):
        self.script.extend([packet(b"", status=b"412 Precondition Failed"),
                            b"HTTP/1.1 200 OK\r\nContent-Length: 12\r\n\r\n{}"])
        with self.assertRaises(worker.error.HTTPError):
            worker.public_landing(worker.Client())
        with self.assertRaises(OSError):
            worker.subtitle_bytes("https://i0.hdslb.com/test")
        self.assertTrue(all(s.closed for _, s in self.sockets))
