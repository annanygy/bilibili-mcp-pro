"""Offline handshake over any local, Docker or SSH stdio command. Never uses a login."""
import json
import subprocess
import sys

if len(sys.argv) < 2:
    raise SystemExit("usage: python scripts/smoke_stdio.py COMMAND [ARG ...]")

messages = [
    dict(id=1, method="initialize", params=dict(protocolVersion="2025-06-18", capabilities={},
                                                clientInfo=dict(name="offline-check", version="1"))),
    dict(method="notifications/initialized"),
    dict(id=2, method="tools/list"),
]
wire = "".join(json.dumps(dict(jsonrpc="2.0", **m)) + "\n" for m in messages)
result = subprocess.run(sys.argv[1:], input=wire, capture_output=True, text=True, timeout=30, check=True)
answers = {row["id"]: row["result"] for row in map(json.loads, result.stdout.splitlines()) if "id" in row}
tools = {tool["name"] for tool in answers[2]["tools"]}
if not answers[1]["serverInfo"] or tools != {
        "login_status", "search_bilibili", "video_info", "video_formats", "download_video",
        "article_info", "download_article", "download_status", "recent_downloads",
        "protection_status", "video_overview", "video_subtitles", "video_chapters",
        "video_danmaku", "video_comments", "bilibili_hot", "bilibili_user",
        "live_room", "bilibili_account"}:
    raise SystemExit("Unexpected MCP handshake or tool list")
print("MCP stdio OK, 19 tools")
