# Bilibili MCP Pro

[中文](README.md) · [Operations](docs/operations.md) · [Security](SECURITY.md)

[Discussions](https://github.com/annanygy/bilibili-mcp-pro/discussions) · [Report an issue](https://github.com/annanygy/bilibili-mcp-pro/issues/new/choose) · [Contribute](CONTRIBUTING.md)

Self-hosted MCP tools for Bilibili search, source inspection, single-part downloads and Markdown article exports. The server speaks stdio. Files stay on the host running the service. No public port, desktop session or Java runtime is required. Version 0.2.0a1 is an open-source preview with 19 tools and one prompt.

## Install from PyPI

The [PyPI preview](https://pypi.org/project/bilibili-mcp-pro/0.2.0a1/) requires Python 3.11+ and both FFmpeg and ffprobe on PATH. Python 3.12 is recommended. Run these commands in an empty directory.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install 'bilibili-mcp-pro==0.2.0a1'
.venv/bin/bilibili-mcp-pro doctor
```

In the [MCP client example](examples/local.json), set `command` to the absolute path of `.venv/bin/bilibili-mcp-pro`. Omit `doctor` when starting the server.

## Prebuilt container

[Docker Hub](https://hub.docker.com/r/annanygy/bilibili-mcp-pro) and [GHCR](https://github.com/annanygy/bilibili-mcp-pro/pkgs/container/bilibili-mcp-pro) serve the same Linux AMD64 and ARM64 images with FFmpeg and ffprobe included. Pin the preview version explicitly.

```sh
docker pull annanygy/bilibili-mcp-pro:0.2.0a1
docker run --rm annanygy/bilibili-mcp-pro:0.2.0a1 bilibili-mcp-pro doctor
```

To use GHCR, replace the image reference in both commands with `ghcr.io/annanygy/bilibili-mcp-pro:0.2.0a1`.

This runs a disposable check. For persistent state and downloads, follow the [Compose instructions](docs/operations.md#ghcr) and use the [Docker client example](examples/docker.json). Python distributions are available from [GitHub Releases](https://github.com/annanygy/bilibili-mcp-pro/releases/tag/v0.2.0a1).

## Local installation

Use Linux or macOS, Python 3.11+ and FFmpeg with ffprobe on PATH. If you already have the source, start at the virtual environment step in the repository root.

```sh
git clone https://github.com/annanygy/bilibili-mcp-pro.git
cd bilibili-mcp-pro
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/bilibili-mcp-pro doctor
.venv/bin/python scripts/smoke_stdio.py .venv/bin/bilibili-mcp-pro
```

Replace the executable path in the [JSON](examples/local.json) or [Codex](examples/codex.toml) example. Launch the executable without arguments for MCP. For optional login, run `.venv/bin/bilibili-mcp-pro login` in a private terminal and confirm the QR code with the mobile app. To replace an existing session, add `--replace` and confirm. No credentials are accepted through MCP. Tool prompts and diagnostics are currently in Chinese.

## Docker and remote use

Run `docker compose up -d --build` and `docker compose exec -T bili bilibili-mcp-pro doctor`. Use `docker compose exec bili bilibili-mcp-pro login` for interactive login. [Docker](examples/docker.json) and [SSH](examples/ssh.json) examples use the same container. Replace the SSH alias with a trusted preconfigured alias. Verify host identity first. Restrict remote access to the required command. Access to a Docker daemon can give administrative control of the host.

Default state and downloads use separate named volumes at `/data/state` and `/data/downloads`. Local defaults are `~/.local/state/bilibili-mcp-pro` and `~/Downloads/bilibili-mcp-pro`. Override them using non-overlapping absolute paths in `BILI_STATE_DIR` and `BILI_DOWNLOAD_DIR`. Keep the state directory private. Set `BILI_FFMPEG` or `BILI_FFPROBE` to absolute executable paths if required.

## Explore and analyze

Use `bilibili_hot`, `bilibili_user` and `live_room` to discover material. Use `video_overview` for one part at a time. Follow `continuations` and `next_query` for long transcripts and danmaku. Report incomplete coverage and per-section errors. The `summarize_bilibili` prompt guides the workflow. Use `video_comments` to combine recent and popular samples.

Export subtitles via `video_subtitles` (SRT, ASS, JSON or TXT), chapters via `video_chapters` (FFmetadata or OGM) and timed on-screen comments via `video_danmaku` (ASS, XML or JSON). Only use `bilibili_account` at the account owner's explicit request. It can read private lists and history.

Read workers reuse connections and coalesce identical public queries. A shared queue admits one active media job. Up to three range requests per video run alongside the audio track when a strong ETag is available. New artifacts have SHA-256 baselines. Check `protection_status` offline if a risk warning appears. Stop retries. Paused tasks do not automatically restart. Clients using the same account must share the same service and download root.

## Workflow

1. Check `login_status`. Use `search_bilibili` for videos, users or articles. Resolve a channel via `kind="users"` before using `uploader_uid`. Filters include Beijing publication dates, length, views and up to five pages per request. Engagement ratios rank the scanned candidates only. Report missing metrics.
2. Inspect `video_info` and `video_formats`. Request `download_video` with explicit constraints such as `height=2160`, `dynamic_range="hdr"`, `fps=60`, `codec="hevc"` and `quality_policy="strict"`. Availability depends on the source and account. Unspecified quality defaults to a 1080p ceiling. Use `height="auto"` for the highest available source. Guest downloads require explicit consent via `allow_guest=true`.
3. Use `article_info` to preview a public article and `download_article` to save Markdown with optional local images. Article downloads require login.
4. Poll `download_status` until completed. Reconnect with `recent_downloads`. A submitted job can outlive its client while the host or container keeps running.

For an offline test run after installation, use `.venv/bin/python -B -m unittest discover -s tests`. The media integration test uses synthetic local tracks. The build instructions and release checks are in [operations](docs/operations.md).

## Community and contributions

| I want to… | Where to go |
| --- | --- |
| Ask about installation or a tool | [Q&A](https://github.com/annanygy/bilibili-mcp-pro/discussions/categories/q-a) |
| Discuss an idea or share a workflow | [Ideas](https://github.com/annanygy/bilibili-mcp-pro/discussions/categories/ideas) · [Show and tell](https://github.com/annanygy/bilibili-mcp-pro/discussions/categories/show-and-tell) |
| Report a problem or request a change | [Search issues](https://github.com/annanygy/bilibili-mcp-pro/issues) · [Bug report](https://github.com/annanygy/bilibili-mcp-pro/issues/new?template=01-bug.yml) · [Feature request](https://github.com/annanygy/bilibili-mcp-pro/issues/new?template=02-feature.yml) · [Documentation](https://github.com/annanygy/bilibili-mcp-pro/issues/new?template=03-docs.yml) |
| Contribute code, tests or docs | [Contribution guide](CONTRIBUTING.md) · [Fork](https://github.com/annanygy/bilibili-mcp-pro/fork) · [Open a pull request](https://github.com/annanygy/bilibili-mcp-pro/compare) |

Posts are public. Redact credentials, QR codes, signed URLs, account history and personal paths before sharing logs or screenshots. See [security guidance](SECURITY.md).

## License and responsible use

Independent project, unaffiliated with Bilibili. Use only where authorized under [platform terms](https://www.bilibili.com/protocal/licence.html) and applicable rights. Public visibility alone does not grant permission to automate, download or redistribute. [Apache-2.0](LICENSE) covers the code. See [NOTICE](NOTICE) and review third-party licenses before distributing images.
