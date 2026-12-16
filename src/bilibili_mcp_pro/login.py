"""Interactive-only Bilibili web QR login. Never used by the MCP server."""
from http.client import HTTPSConnection
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time
from urllib.parse import urlencode, urlsplit

from .config import ROOT
from .worker import AccountGuard, GuardStop


def _request(guard, host, path, session=None):
    guard.before_request()
    headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"}
    if session:
        headers["Cookie"] = "SESSDATA=" + session
    conn = HTTPSConnection(host, timeout=10)
    try:
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        guard.check_http(response.status, response.headers.get("Retry-After"))
        if response.status != 200:  # No redirect handling, even on the same host.
            raise ValueError
        reply = json.loads(response.read(1024 * 1024))
        guard.check_json(reply)
        if reply.get("code") != 0 or not isinstance(reply.get("data"), dict):
            raise ValueError
        return reply["data"], response.headers.get_all("Set-Cookie", [])
    finally:
        conn.close()


def _passport(guard, key=None):
    action = "generate" if key is None else "poll"
    params = {"source": "main-web"}
    if key is not None:
        params["qrcode_key"] = key
    return _request(guard, "passport.bilibili.com",
                    "/x/passport-login/web/qrcode/" + action + "?" + urlencode(params))


def _verified_session(guard, headers):
    values = []
    for header in headers:
        # Discard all other cookies and never persist the refresh token.
        cookie = SimpleCookie(header.split(";", 1)[0])
        if "SESSDATA" in cookie:
            values.append(cookie["SESSDATA"].value)
    if len(values) != 1 or not re.fullmatch(r"[A-Za-z0-9%._~+=/-]{1,4096}", values[0]):
        raise ValueError
    nav, _ = _request(guard, "api.bilibili.com", "/x/web-interface/nav?build=0&mobi_app=web", values[0])
    if nav.get("isLogin") is not True:
        raise ValueError
    return values[0]


class TerminalTooSmall(Exception):
    pass


def _draw(url):
    import qrcode

    qr = qrcode.QRCode(border=4)
    qr.add_data(url)
    matrix = qr.get_matrix()
    width = len(matrix)
    cols, lines = shutil.get_terminal_size()
    required = (width + 1) // 2 + 4
    if cols <= width or lines < required:
        raise TerminalTooSmall(f"请将终端放大到至少 {width + 1} 列、{required} 行，再重新登录。")
    # Two square modules per cell. Pin black/white independently of terminal theme.
    matrix.append([False] * width)
    blocks = (" ", "▄", "▀", "█")
    for i in range(0, width, 2):
        row = "".join(blocks[2 * int(a) + int(b)] for a, b in zip(matrix[i], matrix[i + 1]))
        print("\033[30;107m" + row + "\033[0m")


def _scan():
    guard = AccountGuard(ROOT)
    challenge, _ = _passport(guard)
    url, key = challenge["url"], challenge["qrcode_key"]
    origin = urlsplit(url)
    if (origin.scheme != "https" or origin.netloc not in {"account.bilibili.com", "passport.bilibili.com"}
            or not isinstance(key, str) or not 1 <= len(key) <= 256 or len(url) > 1024):
        raise ValueError
    try:
        print("\033[?1049h\033[2J\033[H", end="")
        _draw(url)
        print("请用哔哩哔哩 App 扫码，并在手机上确认。按 Ctrl+C 取消。", flush=True)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            time.sleep(2)
            data, headers = _passport(guard, key)
            if data.get("code") == 0:
                return _verified_session(guard, headers)
            if data.get("code") not in (86101, 86090):
                break
        raise ValueError
    finally:
        print("\033[0m\033[2J\033[H\033[?1049l", end="", flush=True)


def _save(path, value, previous):
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".login-")
    try:
        with os.fdopen(fd, "w", encoding="ascii") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write("SESSDATA=" + value + "\n")
            output.flush()
            os.fsync(output.fileno())
        if previous is None:
            os.link(temp, path)  # Another successful login wins the race.
        else:
            current = path.lstat()
            if (not os.path.samestat(previous, current) or current.st_ctime_ns != previous.st_ctime_ns
                    or current.st_size != previous.st_size):
                raise FileExistsError
            os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def run(session_file: Path, replace: bool = False) -> int:
    """Only an interactive terminal can display a QR or confirm replacement."""
    if not sys.stdin.isatty() or not sys.stdout.isatty() or os.getenv("TERM") == "dumb":
        print("请在可交互的终端中登录，勿重定向输入或输出。", file=sys.stderr)
        return 2
    try:
        session_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory = session_file.parent.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid()
                or directory.st_mode & 0o022):
            print("会话目录必须由当前用户拥有，且其他用户不可写。")
            return 1
        try:
            previous = session_file.lstat()
        except FileNotFoundError:
            previous = None
        if previous is not None:
            if not stat.S_ISREG(previous.st_mode) or previous.st_uid != os.geteuid():
                print("会话文件类型或所有者异常，已停止。")
                return 1
            if not replace:
                print("已有独立会话。换号请加 --replace 并交互确认。")
                return 1
            if input("确认用新扫码账号替换现有会话？输入 yes 确认 ").strip().lower() != "yes":
                return 1
        value = _scan()
        _save(session_file, value, previous)
        print("登录已验证，会话已保存。")
        return 0
    except (TerminalTooSmall, GuardStop) as exc:
        print(str(exc))
        return 1
    except (KeyboardInterrupt, EOFError):
        print("已取消登录。")
        return 130
    except Exception:
        # Network exceptions may include the request URL and private parameters.
        print("登录未完成。请检查终端尺寸、网络及会话目录，然后重新扫码。")
        return 1
