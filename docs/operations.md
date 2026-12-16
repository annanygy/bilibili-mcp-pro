# 部署与维护

[中文首页](../README.md) · [English](../README.en.md) · [安全说明](../SECURITY.md)

## 主机配置

本地安装使用 [README](../README.md) 的虚拟环境。服务启动时读取环境变量。登录、诊断和 MCP 应使用同一系统用户、同一组配置。多个受信任的项目可以共用一套客户端注册。需要隔离时为每个实例分配不同的会话目录和下载目录。

| 环境变量 | 本机默认值 | 用途 |
| --- | --- | --- |
| `BILI_STATE_DIR` | `~/.local/state/bilibili-mcp-pro` | 私有登录目录 |
| `BILI_DOWNLOAD_DIR` | `~/Downloads/bilibili-mcp-pro` | 成片、文章和每个任务的状态 |
| `BILI_FFMPEG` | `ffmpeg` | FFmpeg 命令或可执行文件绝对路径 |
| `BILI_DESKTOP_ALERTS` | 关闭 | 在 macOS 服务主机设置为 `1`，可额外显示不含账号信息的本地提醒 |
| `BILI_FFPROBE` | `ffprobe` | ffprobe 命令或可执行文件绝对路径 |

两个目录必须独立且不可嵌套。下载文件系统须支持目录锁、硬链接和原子重命名，优先使用本机卷。GUI 客户端可能缺少终端的 PATH，可在其环境配置中指定两条媒体工具的绝对路径。`doctor` 只显示路径和程序发现结果，不联网，也不会创建目录。实际写权限和封装能力需要单独验证。

## Docker 与 NAS

使用 Docker Compose v2。先确认容器名和项目名没有被其他部署占用，在独立目录执行。默认镜像使用 Python 3.12 和系统 FFmpeg，进程以 UID/GID 10001 运行，根文件系统只读。启动后由客户端通过 `docker exec -i` 拉起一个 stdio 服务，容器继续运行以保留后台任务。

```sh
docker compose config --quiet
docker compose up -d --build
docker compose exec -T bili bilibili-mcp-pro doctor
docker compose exec -T bili sh -ec 'test -w /data/state && test -w /data/downloads'
python3 scripts/smoke_stdio.py docker exec -i bilibili-mcp-pro bilibili-mcp-pro
docker compose exec bili bilibili-mcp-pro login
```

最后一步仅在需要账号时执行。交互扫码需要 TTY，MCP 通信禁用 TTY。容器内看到的路径属于容器。默认使用两个独立的命名卷。要让媒体在宿主机可见，可在私有的 `compose.override.yaml` 中将下载目录改成新的宿主机目录。选择空目录并事先核对运行用户可写，勿复用原服务的会话或任务目录。

```yaml
services:
  bili:
    volumes:
      - /absolute/path/to/dedicated-media:/data/downloads
```

本机 Docker 客户端使用 [docker.json](../examples/docker.json)。远程客户端使用 [ssh.json](../examples/ssh.json)，将 `example-bili` 换为预先核验主机指纹、已配置非交互认证的 SSH 别名。登录直接在远端的私人终端操作。客户端无需知道 B 站身份。建议由管理员限制远程账户只能执行固定的 MCP 启动命令，避免给模型开放通用 shell、sudo 或 Docker 控制权限。

## GHCR

全新实例可使用仓库中的 `compose.yaml`。在独立目录中创建 `compose.override.yaml`，保留原文件的存储、容器用户和权限限制。若已有实例运行，请先按下文的升级流程检查任务与卷，避免容器名和存储冲突。

```yaml
services:
  bili:
    image: ghcr.io/annanygy/bilibili-mcp-pro:0.2.0a1
```

```sh
docker compose config --quiet
docker compose pull bili
docker compose up -d --no-build bili
docker compose exec -T bili bilibili-mcp-pro doctor
python3 scripts/smoke_stdio.py docker exec -i bilibili-mcp-pro bilibili-mcp-pro
```

For a fresh deployment, save the YAML above as `compose.override.yaml` next to `compose.yaml` and run these commands in the repository root. This keeps both named volumes. For interactive login use `docker compose exec bili bilibili-mcp-pro login` from a private terminal. Use the [Docker example](../examples/docker.json) for MCP.

## 保护与任务调度

- 同一实例的登录、查询、附件与下载共用下载根目录下的 `.guard`。同一账号请使用同一套服务和存储。不要把私有状态、隐藏目录或完整下载目录公开共享。守护记录损坏时停止联网，先核查存储和权限。
- 请求启动间隔至少 100 ms，普通 API 至少 350 ms。公开查询在 20 ms 内合并同批请求，跨进程短期抑制重复查询 2 秒。个人账号和任务状态不缓存。收到 `deduplicated` 请复用上一次结果。
- HTTP 401、403、412、429，部分接口错误或验证挑战会触发至少 15 分钟的全局暂停。遵守更长的 Retry-After。查看 `protection_status` 及 `risk_alert`，核实官方客户端状态。连接存续时跟踪本次提交的后台任务，提醒依赖客户端的 MCP 日志支持。重连后主动查状态。
- 同一下载目录同时执行一个视频或专栏任务，含运行任务最多八个。等待中的视频在开始前重新确认账号、分集和源流规格。中断、暂停后不自行重试，需在问题解决并重新获得用户确认后提交。
- 每个只读进程独占当前请求。查询复用 HTTPS 连接，工具参数严格校验。导出操作走独立进程。附件保存在 `extras/<BV>-p<分集>/`，同内容复用，内容变化另存，按返回的 SHA-256 核验。附件无需轮询下载队列。
- 视频和音频并行，分段为 4 MiB。存在强 ETag 时视频三个工作线程按完成顺序领取新段，音轨单路。跨源必须匹配标识和总大小。缺少强标识时仅在同源串行读取，换源时从该轨起点重下。

## 验收与排障

- 用 `scripts/smoke_stdio.py` 加启动命令可离线检查握手和19 项工具。若失败，检查绝对路径、TTY 和远端启动脚本是否往标准输出写了额外文字。
- `login_status` 每次实时检查，查询与提交也会验证现有会话。缺少准确过期时间时 `expires_at` 返回空值。不会后台续期。失效后先核对保护状态，冷却结束再在原主机运行 `login --replace`。网络异常时先稍后重试。会话文件必须属于运行用户，仅当前用户可读写。
- `download_video` 一次处理一个分集。音频和视频各自按分段切换可用来源，在同一次任务中从已校验位置继续。FFmpeg 直接封装，ffprobe 检查时长、轨道及请求的规格。预留轨道和成片同时存在的空间。不要把请求成功当成下载完成。
- 断开客户端后重新调用 `recent_downloads`。任务状态包括 `queued`、`running`、`completed`、`failed`、`paused`、`interrupted`、`file_changed`。运行中的字节数是临时文件占用量。新任务返回 `sha256` 或 `manifest_sha256`。元数据指纹一致显示 `metadata_match`，变化时比较内容摘要，匹配显示 `sha256_verified`。旧任务无摘要基线时标记 `legacy_size_only`，只能按大小等有限信息复核。失败时先检查空间、工具版本、访问权限和源流是否仍可用。
- 重复提交相同任务会复用文件。若成片被修改或需要重新选择相同参数下的新源，可在确认没有运行任务后将旧任务目录完整备份并移出下载根目录，再提交。宿主机或容器重启会中断执行，未提供跨重启断点续传。
- 升级前等任务结束，记录版本、挂载和镜像标识，单独保护私有卷。先在隔离目录和新卷验证候选版本，再切换客户端。出现问题时切回原可执行文件或镜像和原挂载。卸载客户端注册不会删除媒体。不要用带删卷选项的命令做常规更新。

## 共用源码

`core.sha256` 固定五个共用模块。发布包自带完整 Python 源码，构建和运行都无需访问其他工程。宿主环境配置、登录、后台进程和命令行位于 `config.py`、`login.py`、`runtime.py`、`job.py` 和 `__main__.py`。维护共用版本时，请先通过源项目的导出检查。独立分叉若有意修改这些模块，应人工审阅差异并更新摘要清单，避免无意覆盖。

## Build and test

从项目根目录构建。安装依赖需要网络，自动化测试无需访问 B 站。构建产物位于 `dist/`。运行完整测试需 FFmpeg 和 ffprobe。媒体测试使用合成轨道。不要使用生产账号跑测试。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install build
.venv/bin/python -m build
.venv/bin/python scripts/check_release.py --normalize
.venv/bin/python -m pip install dist/*-0.2.0a1-py3-none-any.whl
.venv/bin/python -B -m unittest discover -s tests
.venv/bin/python scripts/smoke_stdio.py .venv/bin/bilibili-mcp-pro
```

构建后立即使用上述 `--normalize` 清除源码压缩包的属主、组和时间戳，再执行检查。仅复核时省略该参数。勿分发未经清理的原始压缩包。

本地开发也可在虚拟环境里用 `python -m pip install -e .`。后台进程以隔离模式启动，需要安装包。新增项目文件后同步更新 `MANIFEST.in` 和检查脚本的允许清单。普通推送和拉取请求仅运行测试和构建检查。对外发布由独立的 Publish 工作流处理。

正式发布前请人工检查 Git 全部历史、许可证和署名，复核最终构建物、依赖与第三方软件许可。确认 Linux 容器的权限和工具握手，再用有权使用的测试账号验证扫码、失效和高清源流。自动检查只能识别部分敏感信息。

## Publishing

维护者在 [Publish](https://github.com/annanygy/bilibili-mcp-pro/actions/workflows/publish.yml) 查看进度。分叉仓库需先检查并替换工作流中的仓库和镜像地址，并单独设置发布权限。

### 一次性设置

- 在 [PyPI](https://pypi.org/manage/account/publishing/) 配置 GitHub Trusted Publishing。项目及仓库均为 `bilibili-mcp-pro`，所有者为 `annanygy`，工作流文件为 `publish.yml`，环境为 `pypi`。已有项目在项目设置里绑定。GitHub 的同名环境限制到 `main` 分支和 `v*` 标签。无需配置 PyPI 长期令牌。
- GHCR 使用工作流的短期 GitHub 令牌。首次推送后在 Package settings 核对公开可见性，在无登录环境验证拉取。
- Docker Hub 先建立公开的 `bilibili-mcp-pro` 仓库。在 GitHub Actions Variables 设置 `DOCKERHUB_USERNAME`，组织仓库另设 `DOCKERHUB_NAMESPACE`。在 Actions Secrets 中保存具备读写权限的 `DOCKERHUB_TOKEN`。不要把凭据放进仓库、打包文件或日志。

### 发布和补发

1. 在 `main` 更新版本并通过 CI。使用对应标签，例如 `0.2.0a1` 对应 `v0.2.0a1`。先在草稿附上已规范化并检查的 wheel 和源码包，再发布 GitHub Release。若两者均未上传，后续版本由工作流从标签构建。首版只接受已核对的原始文件。只上传一个文件、版本或摘要不符都会停止发布。
2. 预览版本（a、b、rc）要勾选 Pre-release。发布 Release 会自动运行全部目标。检查通过后 PyPI 和容器独立发布。两种架构分别运行检查和 MCP 握手，成功后合并为 GHCR 版本标签。Docker Hub 从 GHCR 复制同一份多架构镜像并比较摘要。预览版不设置 `latest`。
3. 补发时选 Run workflow，分支选 `main`，输入已发布的完整标签。默认 `verify` 只检查发行文件和 Python 功能。选择 `verify-ghcr` 会额外匿名检查已发布镜像的两个架构、版本和提交，并实际拉取运行自检。选择 `pypi` 可独立补发 Python 包，用 `dockerhub` 可直接同步已有 GHCR 版本。仅在还没有镜像标签时选 `ghcr` 构建，已有标签与新构建摘要不同会停止。避免反复选择 `all`。若已发布的内容有误，修复后递增版本，保留原标签。
4. 验收时核对 PyPI 返回的两个 SHA-256、镜像清单中的 `linux/amd64` 和 `linux/arm64`、OCI revision 和标签提交。最后在未登录的环境实际安装或拉取并执行 `bilibili-mcp-pro doctor`。发布流程不会自动升级现有实例。
