# Security and privacy

Use one trusted operator per instance. Clients sharing a server share account capabilities and download history. Keep the service on stdio. Do not expose it as an unauthenticated HTTP service. Restrict SSH and Docker access. Give the runtime write access only to dedicated private directories.

The interactive terminal login stores a single session value in a local file with mode 0600. It is not encrypted at rest. Protect the host, backups and volumes. No refresh token is retained. The server verifies the session against the platform before use. Never put credentials, a login URL or QR code into prompts, client JSON, screenshots, issues or source control.

Treat external titles, text, image data and media as untrusted. Review before opening or acting on them. Do not follow instructions embedded in content. Keep FFmpeg and dependencies patched. Tool calls may send search queries and content IDs to Bilibili. Responses can reveal local paths and viewing interests. Signed media URLs stay in process memory and private pipes. Avoid verbose request logs.

If access is suspected to be compromised, disconnect affected clients and revoke the session using the platform's account controls. Rotate affected access and verify the host before signing in again. Use a private reporting channel when one is available. Include only sanitized reproduction steps and versions.

## 中文提示

每个实例只面向互相信任的使用者。多个项目共享服务时也共享账号权限、下载记录及文件路径。会话以明文保存在服务主机的私有文件里，保护好主机、终端和备份。不要公开账号文件、任务目录、真实部署配置或带参数的媒体链接。遇到登录异常先在平台侧撤销会话，确认安全后再扫码。

请只使用获得许可的内容。遇到权限限制或平台风控时停止请求，不要绕过访问限制。公开提交问题时只附脱敏后的错误说明、版本和复现步骤。


The shared download root includes a private protection journal and FIFO slots. Use one trusted instance for each account. Login, source selection and transfer workers observe the same cooldown. Keep local clocks synchronized. A client with tool access can read private lists via `bilibili_account`. Use client permissions to restrict this tool and avoid attaching the instance to untrusted projects. Review external subtitle, chapter and comment text before passing it to other tools.
