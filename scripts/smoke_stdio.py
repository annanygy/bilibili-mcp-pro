"""Offline handshake over any local, Docker or SSH stdio command. Never uses a login."""
import asyncio
import json
import sys


EXPECTED = {
    "login_status", "search_bilibili", "video_info", "video_formats", "download_video",
    "article_info", "download_article", "download_status", "recent_downloads",
    "protection_status", "video_overview", "video_subtitles", "video_chapters",
    "video_danmaku", "video_comments", "bilibili_hot", "bilibili_user",
    "live_room", "bilibili_account",
}


async def exchange(proc, method, request_id=None, **params):
    message = dict(jsonrpc="2.0", method=method, params=params)
    if request_id is not None:
        message["id"] = request_id
    proc.stdin.write(json.dumps(message).encode() + b"\n")
    await proc.stdin.drain()
    if request_id is None:
        return
    while line := await proc.stdout.readline():
        reply = json.loads(line)
        if "id" not in reply and "method" in reply:
            continue  # Ignore server notifications while awaiting our response.
        if reply.get("id") != request_id or not isinstance(reply.get("result"), dict):
            raise RuntimeError(f"Invalid MCP response to {method}")
        return reply["result"]
    raise RuntimeError(f"MCP connection closed before {method} response")


async def check(command):
    proc = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=8 << 20)
    try:
        # Closing stdin early can cancel pending requests, especially via docker exec.
        hello = await exchange(proc, "initialize", 1, protocolVersion="2025-06-18",
                               capabilities={}, clientInfo={"name": "offline-check", "version": "1"})
        if not hello.get("serverInfo"):
            raise RuntimeError("Missing MCP server info")
        await exchange(proc, "notifications/initialized")
        result = await exchange(proc, "tools/list", 2)
        tools = result["tools"]
        if len(tools) != len(EXPECTED) or {tool["name"] for tool in tools} != EXPECTED:
            raise RuntimeError("Unexpected MCP tool list")
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        raise RuntimeError(f"MCP process exited with code {proc.returncode}")
    print(f"MCP stdio OK, {len(EXPECTED)} tools")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: python scripts/smoke_stdio.py COMMAND [ARG ...]")
    asyncio.run(asyncio.wait_for(check(sys.argv[1:]), 30))
