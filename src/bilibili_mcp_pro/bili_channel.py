"""Bounded, session-scoped worker channels for read-only Bilibili MCP calls."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path

# Both ends enforce the same list. Export modes and task submission always use
# a separate, one-shot process. No status, account data or tool result cache.
READS = dict.fromkeys(("login", "search", "detail", "formats", "article_info",
                       "comments", "overview", "status", "recent", "hot", "user", "live", "account",
                       "protection"))
READS.update(subtitles=("text", "list"), chapters=("list",), danmaku=("stats", "lines"))
# Opt in only public queries. Login state, protection alerts, personal lists
# and local task status must be read afresh, even within the same burst.
MERGEABLE = {"search", "detail", "formats", "article_info", "comments", "overview",
             "hot", "user", "live", "subtitles", "chapters", "danmaku"}
MERGE_WINDOW = 0.02
SOURCES = tuple(Path(__file__).with_name(name + ".py") for name in ("worker", "config", "bili_channel"))


def readonly(params):
    op = params["op"]
    return op in READS and (READS[op] is None or params.get("mode") in READS[op])


def version():
    return tuple((s.st_ino, s.st_mtime_ns, s.st_size) for s in (p.stat() for p in SOURCES))


class Channel:
    """One outstanding request per channel. A cancelled read poisons the stream."""
    def __init__(self, command):
        self.command = command
        self.process = None
        self.version = None
        self.seq = 0

    async def close(self):
        process, self.process = self.process, None
        if process is None:
            return
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), 0.75)
        except asyncio.TimeoutError:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()

    async def exchange(self, params):
        current = version()
        if self.process is not None and (self.process.returncode is not None or self.version != current):
            await self.close()
        if self.process is None:
            self.process = await asyncio.create_subprocess_exec(
                *self.command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=8 * 1024 * 1024)
            self.version = current
        process = self.process
        self.seq += 1
        process.stdin.write(json.dumps([self.seq, params], ensure_ascii=False).encode() + b"\n")
        await process.stdin.drain()
        line = await process.stdout.readline()
        if not line.endswith(b"\n"):
            raise EOFError
        reply = json.loads(line)
        if not (isinstance(reply, list) and len(reply) == 2 and type(reply[0]) is int
                and reply[0] == self.seq and isinstance(reply[1], dict)):
            raise ValueError("MCP response mismatch")
        return reply[1]


class ReadPool:
    def __init__(self, command, size=2):
        self.channels = [Channel(command) for _ in range(size)]
        self.free = asyncio.LifoQueue()
        for channel in self.channels:
            self.free.put_nowait(channel)
        self.pending = {}
        self.waiters = {}
        self.capacity = asyncio.Semaphore(64)
        self.closed = False

    async def close(self):
        self.closed = True
        tasks = tuple(self.waiters)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(*(c.close() for c in self.channels))

    async def request(self, params):
        if not readonly(params):
            raise ValueError("read-only transport")
        if self.closed:
            raise OSError("pool closed")
        if params["op"] not in MERGEABLE:
            return await self._exchange(params)
        key = json.dumps(params, ensure_ascii=False, sort_keys=True, allow_nan=False)
        if key not in self.pending:
            # Bound distinct batches; duplicates do not need their own slots.
            await self.capacity.acquire()
            if self.closed:
                self.capacity.release()
                raise OSError("pool closed")
            if key in self.pending:
                self.capacity.release()
            else:
                task = asyncio.create_task(self._exchange(json.loads(key), key))
                self.pending[key] = task
                self.waiters[task] = 0
        task = self.pending[key]
        self.waiters[task] += 1
        try:
            # One caller's timeout must not cancel the other callers' read.
            result = await asyncio.shield(task)
            return deepcopy(result) if self.waiters[task] > 1 else result
        finally:
            self.waiters[task] -= 1
            if not self.waiters[task]:
                del self.waiters[task]
                self.capacity.release()
                if self.pending.get(key) is task:
                    del self.pending[key]
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def _exchange(self, params, key=None):
        if key is not None:
            await asyncio.sleep(MERGE_WINDOW)
        channel = await self.free.get()
        try:
            # Seal before the worker can check login. Late arrivals must not see
            # a response from an account that may have signed out meanwhile.
            if key is not None:
                del self.pending[key]
            if self.closed:
                raise OSError("pool closed")
            try:
                return await channel.exchange(params)
            except (EOFError, ConnectionError):
                # A stale worker channel may disappear between checking it and writing.
                await channel.close()
                return await channel.exchange(params)
        except BaseException:
            await channel.close()
            raise
        finally:
            self.free.put_nowait(channel)
