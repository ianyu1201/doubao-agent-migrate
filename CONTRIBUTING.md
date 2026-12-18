# 开发和候选发行

```bash
uv sync --locked
uv run --locked pytest -q
./wb2doubao demo --json
uv build
python3 scripts/build_release.py
```

本地候选 ZIP 内置 `MANIFEST.sha256`。可解压后运行 `shasum -a 256 -c MANIFEST.sha256`，再在解压目录建立本地环境并跑演示和测试。外置 `.zip.sha256` 用于校验整个候选包。

发布前审阅 `git status --short --untracked-files=all`、拟跟踪文件和候选 ZIP 清单。版本由 pyproject.toml 管理。确认 LICENSE 和材料权利后再创建远端仓库、选择签名与发布流程，使用届时实际的远端、标签和包名记录安装命令。建议团队评估 Apache-2.0 或 MIT。当前候选尚未选择许可证、签名、上架或推送。
