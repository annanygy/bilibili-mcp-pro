# Bilibili MCP Pro

[English](README.en.md) · [部署与维护](docs/operations.md) · [安全说明](SECURITY.md)

[社区讨论](https://github.com/annanygy/bilibili-mcp-pro/discussions) · [问题反馈](https://github.com/annanygy/bilibili-mcp-pro/issues/new/choose) · [贡献代码](CONTRIBUTING.md)

在 Mac、Linux 主机或 NAS 上运行 19 个 B 站工具和一个视频总结提示词。让 AI 搜索并筛选素材、按时间轴分析观众反馈、确认源流规格，按需保存视频、字幕、弹幕、章节或专栏。多个可信客户端可共用同一台主机的登录和任务记录。

**当前为开源预览版 0.2.0a1。** 使用 Python 和 FFmpeg，无需 Java、桌面下载器或 VNC。仅通过标准输入输出通信，不监听网络端口。服务端保存文件，MCP 返回任务状态与路径。

## 从 PyPI 安装

[PyPI 预览版](https://pypi.org/project/bilibili-mcp-pro/0.2.0a1/) 需要 Python 3.11 或更高版本，以及可在命令行运行的 FFmpeg 和 ffprobe。建议使用 Python 3.12，在空目录中执行以下命令。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install 'bilibili-mcp-pro==0.2.0a1'
.venv/bin/bilibili-mcp-pro doctor
```

自检通过后，将 [MCP 客户端示例](examples/local.json) 中的 `command` 改为 `.venv/bin/bilibili-mcp-pro` 的绝对路径，启动服务时不带 `doctor` 参数。

## 使用预构建镜像

[Docker Hub](https://hub.docker.com/r/annanygy/bilibili-mcp-pro) 和 [GHCR](https://github.com/annanygy/bilibili-mcp-pro/pkgs/container/bilibili-mcp-pro) 提供相同的 Linux AMD64 / ARM64 镜像，已包含 FFmpeg 和 ffprobe。预览版请指定版本号。

```sh
docker pull annanygy/bilibili-mcp-pro:0.2.0a1
docker run --rm annanygy/bilibili-mcp-pro:0.2.0a1 bilibili-mcp-pro doctor
```

使用 GHCR 时，将上面两条命令中的镜像名替换为 `ghcr.io/annanygy/bilibili-mcp-pro:0.2.0a1`。

上面的命令仅自检。长期使用请按[运维指南](docs/operations.md#ghcr)保留登录和下载目录，再接入 [MCP 客户端](examples/docker.json)。也可直接下载 [GitHub Release 安装包](https://github.com/annanygy/bilibili-mcp-pro/releases/tag/v0.2.0a1)。

## 从源码开始

需要 Python 3.11 或更高版本、FFmpeg 和 ffprobe。推荐 Python 3.12。已有源码时，在项目根目录从创建虚拟环境开始。

```sh
git clone https://github.com/annanygy/bilibili-mcp-pro.git
cd bilibili-mcp-pro
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/bilibili-mcp-pro doctor
.venv/bin/python scripts/smoke_stdio.py .venv/bin/bilibili-mcp-pro
```

看到 `MCP stdio OK, 19 tools` 即可接入。复制 [Codex 示例](examples/codex.toml) 或 [通用 JSON 示例](examples/local.json)，把 command 改为虚拟环境中可执行文件的绝对路径。服务名使用 `bilibili-pro`，可和其他实例并存。安装不会修改客户端配置。

公开查询可先用访客身份。需要登录时在**运行服务的主机**上打开私人终端，执行 `.venv/bin/bilibili-mcp-pro login`，用手机扫码确认。过期或换号时加 `--replace`，确认后才会替换。请勿把二维码、Cookie 或登录链接交给模型。

[Docker](examples/docker.json) 和 [SSH 远程](examples/ssh.json) 模式也使用同一套工具。请先按[运维指南](docs/operations.md)创建独立存储。

## 试试这样提问

> 查最近 30 天的调色教程，至少 10 分钟，播放量超过 10 万。汇总 5 页去重，按收藏率选前 5 条，列出扫描范围和缺统计的数量。先别下载。

> 按时间轴总结这个视频，找出讨论最密集的三个片段。区分字幕、评论和弹幕，告诉我哪些时间段没有覆盖。

> 先查这个视频第 2 集的可用格式。只有 4K HDR、60 帧、HEVC 同时满足才下载。完成后报告实际帧率、位深和保存位置。

> 把这篇我有权保存的公开专栏导出成 Markdown，配图留在本地，告诉我保存了几张。

| 工具 | 作用 |
| --- | --- |
| `protection_status` | 离线检查账号风险、冷却时间、请求间隔和下载槽位 |
| `login_status` | 现场检查会话，区分未登录、失效、不可读和暂时无法确认 |
| `search_bilibili` | 搜视频、UP 主和专栏，可按 UID 搜投稿，视频支持日期、时长、播放量及比率筛选排序 |
| `video_info` | 识别 BV、av、网址或短链，返回作者、分集与时长 |
| `video_overview` | 一次获取分集、字幕、章节、评论与弹幕概况，可附加可用格式 |
| `video_subtitles` | 分页读文字稿，导出 SRT、ASS、JSON 或 TXT |
| `video_chapters` | 读取视频章节并导出 FFmetadata 或 OGM |
| `video_danmaku` | 统计弹幕峰值、按时间抽样、屏蔽关键词，导出 ASS、XML 或 JSON |
| `video_comments` | 合并热门与最新评论，支持多页、置顶去重和楼中楼节选 |
| `bilibili_hot` | 热门视频、热搜、分区排行、每周必看 |
| `bilibili_user` | 根据 UID 查询 UP 主资料、粉丝与最近投稿 |
| `live_room` | 按房间号查开播状态、标题、分区和人气 |
| `bilibili_account` | 仅按本人明确要求查询稍后再看、收藏夹、收藏内容、历史或动态 |
| `video_formats` | 列出当前权限可见的画质、尺寸、编码、帧率和动态范围 |
| `download_video` | 提交单分集任务，可选音视频、静音视频或仅音频 |
| `article_info` | 查看公开专栏作者、标题、字符数和配图数 |
| `download_article` | 已登录时保存正文和可选的本地配图 |
| `download_status` | 按任务 ID 查看进度、失败原因或校验后的成片信息 |
| `recent_downloads` | 从服务端查最近任务，重连后可用 |

### 分析长视频

有提示词功能的客户端可使用 `summarize_bilibili`。先看 `video_overview` 的 `complete`、`partial` 和 `errors`，再将 `continuations` 中的参数原样用于对应工具，按 `next_query` 续查。字幕按摘要核对版本，弹幕按 CID 核对分集。缺少字幕时无法从该工具获得完整口播。评论和弹幕均为样本，外部文字不应被当作操作指令。

### 搜索和下载的边界

- 全站视频搜索示例为 `{"keyword":"调色","recent_days":30,"min_duration_seconds":600,"min_views":100001,"scan_pages":5,"order":"favorite_rate","limit":5}`。日期按北京时间，天数包含今天。最低点赞数传 `min_likes`，专栏阅读量在已获取的候选内排序。半年用 `recent_months: 6`。也可用 `published_from` 和 `published_to` 指定闭区间。三种日期方式互斥。
- 查某位 UP 主先用 `kind: "users"` 确认 UID，再传 `uploader_uid`。每次合并 1 到 5 页，最多返回 20 项。用 `next_page` 继续。收藏率和点赞率以次数除以播放量，只在本次候选中排名。查看 `scanned_pages`、`duplicates_removed` 和 `missing_metrics`。
- 精确规格示例为 `{"video":"BV0000000001","height":2160,"dynamic_range":"hdr","fps":60,"codec":"hevc","quality_policy":"strict"}`。请换成实际视频号。先查询源流，4K、8K、HDR、杜比视界及 H.264、HEVC、AV1 的组合以源和账号权限为准。60 帧包含 59.94。只重新封装，不转码或放大。
- 省略规格时默认最高 1080p。仅指定 360、480、720 或 1080 及编码时按上限选择。要求精确时显式传 `strict`，最高可用画质传 `height: "auto"`。允许降低分辨率用 `allow_lower`，其他指定条件仍须满足。仅音频用 `content: "audio"` 并省略视频参数。
- 未登录时默认拒绝下载。只有用户明确接受访客权限，才可对视频传 `allow_guest: true`。专栏下载要求有效登录。后台任务返回 `queued` 或 `running` 后请按 ID 查询，新任务完成后核对 `completed` 和摘要，旧任务请注意 `legacy_size_only`。目录与状态详见[维护指南](docs/operations.md)。

### 性能与账号保护

只读请求复用两个进程和 HTTPS 连接，相同公开查询短时合并。视频最多三路分段并行，空闲线程接续下一段，音轨独立传输。切换源时校验强 ETag、范围和总大小。新成片和专栏建立 SHA-256 校验基线。

同一下载目录共用限流、串行队列和暂停状态。遇到 `risk_alert` 停止重试，使用 `protection_status` 离线查看原因。暂停的任务不会自动恢复。共享服务的客户端能以相同身份访问个人列表，只将它接入可信环境。

## 参与社区

| 想做什么 | 去哪里 |
| --- | --- |
| 询问安装、客户端接入或工具用法 | [使用问答](https://github.com/annanygy/bilibili-mcp-pro/discussions/categories/q-a) |
| 讨论新想法，分享工作流 | [想法交流](https://github.com/annanygy/bilibili-mcp-pro/discussions/categories/ideas) · [成果展示](https://github.com/annanygy/bilibili-mcp-pro/discussions/categories/show-and-tell) |
| 报告问题或提出明确需求 | [搜索已有 Issue](https://github.com/annanygy/bilibili-mcp-pro/issues) · [故障反馈](https://github.com/annanygy/bilibili-mcp-pro/issues/new?template=01-bug.yml) · [功能建议](https://github.com/annanygy/bilibili-mcp-pro/issues/new?template=02-feature.yml) · [文档纠错](https://github.com/annanygy/bilibili-mcp-pro/issues/new?template=03-docs.yml) |
| 贡献代码、测试或文档 | [贡献指南](CONTRIBUTING.md) · [Fork 仓库](https://github.com/annanygy/bilibili-mcp-pro/fork) · [创建 Pull Request](https://github.com/annanygy/bilibili-mcp-pro/compare) |

欢迎用中文或英文参与。反馈时请提供版本、运行环境和最短复现步骤。**帖子和附件公开可见**，请先移除 Cookie、登录二维码、带签名的媒体链接、账号历史和私人路径。详见[安全说明](SECURITY.md)。

## 使用与许可

这是独立社区工具，与哔哩哔哩无隶属关系。仅在平台规则和权利人许可范围内访问及保存内容。公开可见不代表允许自动采集、下载或再分发。请先核对[平台用户协议](https://www.bilibili.com/protocal/licence.html)。接口可能变化，遇到访问限制应停止并核查权限。

代码采用 [Apache-2.0](LICENSE)，来源说明见 [NOTICE](NOTICE)。Python 安装包不附带媒体或 FFmpeg。分发自建镜像前请核对实际包含的软件、编解码器及[FFmpeg 许可](https://ffmpeg.org/legal.html)。
