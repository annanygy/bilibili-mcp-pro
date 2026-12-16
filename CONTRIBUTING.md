# 参与贡献 · Contributing

欢迎用中文或英文提交问题、文档修正、测试和代码。小改动可以直接发 PR。若准备变更工具参数、任务格式或账号权限，建议先在[想法区](https://github.com/annanygy/bilibili-mcp-pro/discussions/categories/ideas)讨论兼容性。

Chinese and English contributions are welcome. Small fixes can go straight to a pull request. For changes to tool contracts, task formats or account access, consider discussing compatibility in [Ideas](https://github.com/annanygy/bilibili-mcp-pro/discussions/categories/ideas) first.

## 反馈问题 · Report a problem

先[查找已有 Issue](https://github.com/annanygy/bilibili-mcp-pro/issues)，再[选择反馈表单](https://github.com/annanygy/bilibili-mcp-pro/issues/new/choose)。描述版本、客户端、复现步骤和实际结果即可。出现 `risk_alert` 后请停止重试，无需为收集日志再次触发限制。

Search existing issues before opening a new one. Use public examples or synthetic data. Stop retrying if you see a risk warning. Follow the [security guidance](SECURITY.md) and keep credentials, QR codes, signed URLs, private paths and account history out of posts and attachments.

## 本地开发 · Local development

1. [Fork 仓库](https://github.com/annanygy/bilibili-mcp-pro/fork)，克隆自己的副本并创建主题分支。Clone your fork and work on a topic branch.
2. 准备 Python 3.11+、FFmpeg 和 ffprobe，在项目根目录运行以下命令。Run these commands from the project root.
3. 按改动补充测试或文档。测试使用合成数据，无需 B 站账号。Add regression coverage where relevant. The suite runs offline after installation.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python -B -m unittest discover -s tests
.venv/bin/python scripts/smoke_stdio.py .venv/bin/bilibili-mcp-pro
```

仅改文档时，可说明已检查的链接或示例。新增文件时请核对 `MANIFEST.in` 与 `scripts/check_release.py` 的文件清单。修改 `core.sha256` 中的模块时，请先审阅差异，再按原顺序更新对应摘要。详见[构建与检查](docs/operations.md#build-and-test)。

For documentation changes, describe the links or examples you verified. New files must be reflected in the source manifest and release allowlist. If you edit a module listed in `core.sha256`, review the diff and update the affected hash in place.

## 提交改动 · Open a pull request

推送到自己的 Fork 后，[比较分支并创建 PR](https://github.com/annanygy/bilibili-mcp-pro/compare)。目标分支选择 `annanygy/bilibili-mcp-pro` 的 `main`，来源选择自己的分支。说明改动原因、验证结果、兼容性影响和关联 Issue。

Push your branch to your fork. Select **compare across forks**, target this repository’s `main` branch and choose your branch as the head. Use the PR template to explain your changes, test results and any compatibility implications.
