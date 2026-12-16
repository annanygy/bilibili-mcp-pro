"""Local-only protection warnings. No platform queries, credentials or media details."""
import asyncio
import os
import sys
import time


async def desktop_warning():
    if sys.platform != "darwin" or os.getenv("BILI_DESKTOP_ALERTS") != "1":
        return
    # Constant source only. A remote message is never interpolated into AppleScript.
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/osascript", "-e",
        'display notification "账号或访问异常，已停止相关请求。请查看 MCP 保护状态。" with title "B 站 MCP 保护提醒"',
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        await asyncio.wait_for(proc.wait(), 3)
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


class Alerts:
    """Watch only this connection's active transfers, using local task status."""
    POLL = 2

    def __init__(self, pool):
        self.pool = pool
        self.watches = {}
        self.last = None
        self.sent = 0

    async def close(self):
        pending = tuple(self.watches.values())
        for watch in pending:
            watch.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    async def observe(self, result, session):
        task = result.get("task_id")
        if task and result.get("state") in ("queued", "running") and task not in self.watches:
            self.watches[task] = asyncio.create_task(self._watch(task, session))
        if result.get("risk_alert"):
            await self.warn(result, session)

    async def warn(self, result, session):
        state = result.get("protection") or result
        event = state.get("event")
        key = event or result["risk_alert"]
        if self.last == key and (event or time.monotonic() - self.sent < 60):
            return
        self.last, self.sent = key, time.monotonic()
        message = "B 站账号保护提醒，请核验登录和访问限制，勿自动重试"
        if type(state.get("last_code")) is int:
            message += f"。返回码 {state['last_code']}"
        if state.get("paused"):
            message += f"。当前暂停，剩余 {state['remaining_seconds']} 秒"
        notices = [desktop_warning()]
        if session is not None:
            notices.append(asyncio.wait_for(session.send_log_message("warning", message, "bilibili"), 3))
        # A disabled desktop or a client without logging must not turn a
        # successful submission into an apparent failure and cause a replay.
        await asyncio.gather(*notices, return_exceptions=True)

    async def _watch(self, task, session):
        try:
            failures = 0
            while True:
                await asyncio.sleep(self.POLL)
                try:
                    result = await asyncio.wait_for(self.pool.request(dict(op="status", task=task)), 10)
                except (OSError, EOFError, ValueError, asyncio.TimeoutError):
                    result = {}
                if result.get("risk_alert"):
                    await self.warn(result, session)
                    return
                if result.get("state") in ("completed", "failed", "interrupted", "file_changed", "paused"):
                    return
                failures = 0 if result.get("state") in ("running", "queued") else failures + 1
                if failures >= 3:
                    if session is not None:
                        await asyncio.gather(asyncio.wait_for(session.send_log_message(
                            "warning", "服务端状态不可用，后台风险提醒已中断，请核对下载任务", "bilibili"), 3),
                            return_exceptions=True)
                    return
        finally:
            self.watches.pop(task, None)
