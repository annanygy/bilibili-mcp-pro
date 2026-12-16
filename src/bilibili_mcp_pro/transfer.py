"""One isolated process per download. No credentials, proxy or remote FFmpeg input."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
import http.client
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

from .config import FFMPEG, ROOT
from .worker import AccountGuard, GuardStop

guard = None  # Initialized only after validating the parent's generation.
_CDN = re.compile(r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+bilivideo\.(?:com|cn)(?::443)?")

CHUNK = 4 * 1024 * 1024
BLOCK = 256 * 1024
VIDEO_LANES = 3
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"


class Failure(Exception):
    """Only a numeric stage/error code can cross the process boundary."""


class InvalidResponse(Exception):
    pass


def endpoint(url):
    if not isinstance(url, str) or not url.isascii() or "\x7f" in url:
        raise Failure(1)
    try:
        parts = urlsplit(url)
    except ValueError:
        raise Failure(1) from None
    if (parts.scheme != "https" or not parts.path.startswith("/")
            or re.search(r"[\x00-\x20\s#\\]", url)
            or not _CDN.fullmatch(parts.netloc)):
        raise Failure(1)
    return parts.hostname, parts.path + ("?" + parts.query if parts.query else "")


def validate(response, start, end, expected):
    headers = response.headers
    if (headers.get_content_type().lower().startswith(("text/", "application/json"))
            or headers.get("Content-Encoding", "identity").lower() != "identity"
            or any(len(headers.get_all(k, [])) > 1 for k in
                   ("Content-Length", "Content-Range", "Transfer-Encoding", "ETag", "Last-Modified"))
            or ("Transfer-Encoding" in headers and ("Content-Length" in headers or not response.chunked))):
        raise InvalidResponse
    length = headers.get("Content-Length")
    if length is not None and not re.fullmatch(r"[0-9]{1,18}", length):
        raise InvalidResponse
    if response.status == 200:
        if start or not length or "Content-Range" in headers or not int(length):
            raise InvalidResponse
        total = size = int(length)
    elif response.status == 206:
        match = re.fullmatch(r"bytes (\d{1,18})-(\d{1,18})/(\d{1,18})", headers.get("Content-Range", ""))
        if not match:
            raise InvalidResponse
        first, last, total = map(int, match.groups())
        size = last - first + 1
        if (first != start or last != min(end, total - 1) or size <= 0
                or (length is not None and int(length) != size)):
            raise InvalidResponse
    else:
        raise InvalidResponse
    etag = headers.get("ETag", "")
    strong = etag if re.fullmatch(r'"[!#-~]{1,256}"', etag) else ""
    identity = (total, strong, "" if strong else (etag, headers.get("Last-Modified", "")))
    if expected is not None and identity != expected:
        raise InvalidResponse
    return identity, size


def write_range(fd, response, offset, size):
    # Each lane owns one non-overlapping byte range. Retry rewrites that range from its start.
    check_at = time.monotonic() + 0.2
    while size:
        data = response.read(min(size, BLOCK))
        if not data or len(data) > size:
            raise InvalidResponse
        # Large HTTP 200 bodies can take minutes. Check a shared stop even
        # without another range request, but avoid taking a lock for every block.
        if guard is not None and time.monotonic() >= check_at:
            guard.check()
            check_at = time.monotonic() + 0.2
        try:
            if os.pwrite(fd, data, offset) != len(data):
                raise Failure(31)
        except OSError as exc:
            raise Failure(31) from exc
        size -= len(data)
        offset += len(data)
    if response.read(1):
        raise InvalidResponse
    if guard is not None:
        guard.check()


def chunk(context, sources, primary, referer, fd, start, expected, stage):
    end = start + CHUNK - 1 if expected is None else min(start + CHUNK, expected[0]) - 1
    headers = {"Range": f"bytes={start}-{end}", "Referer": referer, "User-Agent": UA}
    if expected and expected[1]:
        headers["If-Range"] = expected[1]
    for attempt in range(2 * len(sources)):
        if not start and attempt:
            try:
                os.ftruncate(fd, 0)
            except OSError as exc:
                raise Failure(31) from exc
        index = (primary + attempt) % len(sources)
        host, path = sources[index]
        if guard is None:
            raise GuardStop("账号保护未初始化")
        guard.before_request(media=True)
        try:
            with closing(http.client.HTTPSConnection(host, timeout=20, context=context)) as conn:
                conn.request("GET", path, headers=headers)
                with conn.getresponse() as response:
                    if guard is not None:
                        guard.check_http(response.status, response.headers.get("Retry-After"))
                    if response.status not in (200, 206):
                        if response.status in (401, 403, 412, 429):
                            raise Failure(stage + 3)
                        reason = 1 if response.status == 302 else 3
                        continue
                    identity, size = validate(response, start, end, expected)
                    write_range(fd, response, start, size)
                    return identity, size, index
        except InvalidResponse:
            reason = 2
        except (OSError, http.client.HTTPException):
            reason = 0
    raise Failure(stage + reason)


def track(context, urls, bv, path, sound):
    stage = 20 if sound else 10
    sources = list(dict.fromkeys(endpoint(url) for url in urls))
    referer = "https://www.bilibili.com/video/" + bv
    with open(path, "xb", buffering=0) as out:
        fd = out.fileno()
        while True:
            identity, done, primary = chunk(context, sources, 0, referer, fd, 0, None, stage)
            total, etag, _ = identity
            if done == total:
                break
            if etag:
                # Concurrent writes require a strong identifier on every response.
                lanes = 1 if sound else VIDEO_LANES
                # Assign each range once, independently of out-of-order completion.
                cursor = done
                pending = {}
                with ThreadPoolExecutor(max_workers=lanes) as pool:
                    while cursor < total or pending:
                        while cursor < total and len(pending) < lanes:
                            job = pool.submit(chunk, context, sources, primary, referer, fd, cursor, identity, stage)
                            pending[job] = cursor
                            cursor += CHUNK
                        finished, _ = wait(pending, return_when=FIRST_COMPLETED)
                        # Process all ready results before refilling, in source order.
                        for job in sorted(finished, key=pending.get):
                            del pending[job]
                            _, n, primary = job.result()
                            done += n
                break
            # A weak or absent tag cannot establish identity across mirrors.
            # Stay on the same source. On a transient failure restart this
            # track alone at zero, never mixing a second mirror into the file.
            pinned = [sources.pop(primary)]
            try:
                while done < total:
                    _, n, _ = chunk(context, pinned, 0, referer, fd, done, identity, stage)
                    done += n
                break
            except Failure as exc:
                if not sources or exc.args[0] not in (stage, stage + 1, stage + 2):
                    raise
                os.ftruncate(fd, 0)
        if done != total or os.fstat(fd).st_size != total:
            raise Failure(31)
    return total


def run(bv, quality, mode, video, audio):
    if not re.fullmatch(r"BV[A-Za-z0-9]{10}", bv) or mode not in ("av", "video", "audio"):
        raise Failure(1)
    if bool(video) != (mode != "audio") or bool(audio) != (mode != "video"):
        raise Failure(1)
    # Validate both tracks before sending a single request.
    for url in (*video, *audio):
        endpoint(url)
    out = "audio.m4a" if mode == "audio" else "video.mp4"
    if os.path.lexists(out):
        raise Failure(31)
    context = ssl.create_default_context()
    context.set_alpn_protocols(["http/1.1"])
    cmd = [FFMPEG, "-nostdin", "-n", "-v", "error"]
    tracks = [(video, "video.m4s", False), (audio, "audio.m4s", True)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(track, context, urls, bv, name, sound)
                for urls, name, sound in tracks if urls]
        for job in jobs:
            job.result()
    for urls, name, sound in tracks:
        if urls:
            cmd.extend(["-protocol_whitelist", "file", "-f", "mov", "-i", name])
    if video:
        cmd.extend(["-map", "0:V:0"])
    if audio:
        cmd.extend(["-map", "1:a:0" if video else "0:a:0"])
    cmd.extend(["-map_chapters", "-1", "-map_metadata", "-1"])
    cmd.extend(["-c", "copy"])
    if quality == "126" or mode != "av":
        cmd.extend(["-strict", "unofficial"])
    # An exclusive final link avoids replacing a concurrent writer, even a dangling symlink.
    with tempfile.TemporaryDirectory(dir=".", prefix=".mux-") as tmp:
        staged = Path(tmp) / out
        cmd.extend(["-f", "mp4", str(staged)])
        guard.check()
        if (subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL).returncode or staged.is_symlink()
                or not staged.is_file() or not staged.stat().st_size):
            raise Failure(30)
        guard.check()
        try:
            os.link(staged, out, follow_symlinks=False)
        except OSError:
            raise Failure(31) from None


def read_tracks(text):
    lines = text.splitlines()
    if lines.count("") != 1:
        raise Failure(1)
    boundary = lines.index("")
    return lines[:boundary], lines[boundary + 1:]


def main():
    global guard
    os.umask(0o077)
    try:
        if (len(sys.argv) != 6 or not re.fullmatch("[0-9]{1,3}", sys.argv[2])
                or not re.fullmatch("[1-9][0-9]{0,3}", sys.argv[3])
                or not re.fullmatch("[0-9]{1,20}", sys.argv[5])):
            raise Failure(1)
        guard = AccountGuard(ROOT, generation=int(sys.argv[5]))
        guard.check()
        raw = sys.stdin.read((8 << 20) + 1)
        if len(raw) > 8 << 20:
            raise Failure(1)
        video, audio = read_tracks(raw)
        run(sys.argv[1], sys.argv[2], sys.argv[4], video, audio)
    except GuardStop:
        sys.exit(32)
    except Failure as exc:
        sys.exit(exc.args[0])
    except Exception:
        sys.exit(1)


if __name__ == "__main__":
    main()
