"""POSIX host integration. Only validated paths and fixed executable names enter argv."""
import http.cookiejar
import json
import os
import re
import signal
import stat
import subprocess
import sys
import time
import threading


def load_session(path, host, problem):
    if path.resolve() != path:
        raise problem("会话路径异常")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb", buffering=0) as stream:
        meta = os.fstat(fd)
        if (not stat.S_ISREG(meta.st_mode) or meta.st_mode & 0o077
                or meta.st_uid != os.geteuid() or meta.st_size > 4112):
            raise problem("会话文件类型、大小或权限异常")
        line = stream.read(4113).decode("ascii")
    match = re.fullmatch(r"SESSDATA=([A-Za-z0-9%._~+=/-]{1,4096})\n?", line)
    if not match:
        raise problem("会话格式异常")
    return http.cookiejar.Cookie(
        version=0, name="SESSDATA", value=match[1], port=None, port_specified=False,
        domain=host, domain_specified=False, domain_initial_dot=False,
        path="/x/", path_specified=True, secure=True, expires=None, discard=True,
        comment=None, comment_url=None, rest={})


def login_result(state):
    messages = {
        "active": "登录有效",
        "missing": "尚未登录，请在服务端执行 bilibili-mcp-pro login",
        "invalid": "登录已失效或被撤销，请在服务端执行 bilibili-mcp-pro login --replace",
        "unreadable": "会话不可读，请检查目录、所有者与文件权限",
        "unknown": "B 站未能确认会话，请稍后再查",
    }
    logged_in = {"active": True, "missing": False, "invalid": False}.get(state)
    return dict(state=state, logged_in=logged_in, checked_at=int(time.time()),
                expires_at=None, message=messages[state])


def run_adapter(command, *, input, **kwargs):
    """Enforce the wall-clock budget on both the transfer and the FFmpeg process."""
    with subprocess.Popen(command, stdin=subprocess.PIPE, start_new_session=True, **kwargs) as proc:
        try:
            proc.communicate(input=input, timeout=7200)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            return subprocess.CompletedProcess(command, 124)
        return subprocess.CompletedProcess(command, proc.returncode)


def start_job(fd, ticket, payload):
    # The one-shot worker exits right after submission. File locks stay alive in
    # the new interpreter. Signed URLs remain in a private pipe, never cmdline.
    body = json.dumps(payload, ensure_ascii=False).encode()
    if len(body) > 32 << 20:
        raise ValueError("Task data exceeds the size limit")
    proc = subprocess.Popen([sys.executable, "-IB", "-m", "bilibili_mcp_pro.job", str(fd), str(ticket.fd)],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True, pass_fds=(fd, ticket.fd))
    # Long-lived callers reap completed jobs. Short-lived ones can still exit.
    threading.Thread(target=proc.wait, daemon=True).start()
    with proc.stdin:
        proc.stdin.write(body)
