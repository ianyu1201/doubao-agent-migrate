# 迁移产物的本地运行

准备 Python 3.11+ 和 uv，在仓库根目录安装锁定依赖。安装同时启用 CLI 和 MCP，使用 Python 自带的 SQLite 保存状态。

```bash
uv sync --locked --no-dev
uv run --locked --no-dev wb2doubao runtime deps
uv run --locked --no-dev wb2doubao runtime demo --json
```

`runtime deps` 显示实际安装的 wb2doubao、PyYAML、markdown-it-py、jsonschema 和 SQLite 版本。工具及 MCP 通过相同虚拟环境安装。演示和本地运行不调用 Node、dbx、豆包 CLI、外部脚本或模型。批量规划会报告缺少的脚本和工具，把相应技能放进审核区。如此类技能后续增加受审查的运行适配，适配依赖需显式纳入安装清单并验证。

## 使用自己的迁移批次

先用 `wb2doubao agent` 选择并确认。然后把输出的运行目录交给下列命令。

```bash
./wb2doubao runtime catalog --run "$RUN_DIR" --json
./wb2doubao runtime start --run "$RUN_DIR" --task "$ASSET_ID" --json
./wb2doubao runtime context --run "$RUN_DIR" --session "$SESSION_ID" --json
./wb2doubao runtime skill-context --run "$RUN_DIR" --session "$SESSION_ID" --skill "$NAME" --json
```

- **技能**。工具验证 ZIP 指纹，按需返回已批准的指令与参考资料，由宿主 Agent 执行普通迁入技能。两套随仓库交付的样例有确定性本地适配器，使用 `runtime invoke --input "$INPUT"` 执行。适配器绑定审查过的完整技能指纹，同名但内容变化的技能走宿主上下文。
- **记忆**。每次 `runtime start` 加载同一批次已审核的个人记忆。审核区里的本机原始候选、项目或共享规则不自动注入个人会话。用明确且无冲突的「交付编号前缀」规则可直接驱动 `runtime delivery-id --sequence 7`。其他偏好作为上下文由宿主解释。
- **旧任务**。以资产 ID 起会话时载入源任务进度、下一步和已完成事项。实际完成本次工作后，用 `runtime advance --run "$RUN_DIR" --session "$SESSION_ID" --operation-id "$OP_ID" --revision 0 --progress "本次结果" --complete` 记录进度。省略 `--complete` 可保留进行中。新会话自动看到同一批次的最新进度，同一个操作 ID 重试会复用结果，旧版本的并发写入会被拒绝。当前写入范围是这份批次的本地状态。

本地会话和任务状态存于批次的私有 `runtime/state.sqlite`。移除整份运行目录会同时移除其本地状态。批次之间隔离。

## 本地 MCP 宿主

```bash
uv run --locked --no-dev wb2doubao-mcp --runtime-run "$RUN_DIR"
```

向支持本地 stdio 的宿主显式挂载某一批次后，可以列出技能和任务、开始或读取会话、取得 Skill 或调用确定性适配器、应用编号记忆。宿主获得的是这份批次内已批准的上下文。实际使用时保持宿主在授权范围内，任务进度写入通过用户操作的 CLI 完成。

豆包开放平台插件文档描述的是远程 MCP 接入。本地 stdio 的实测证据适用于支持它的宿主。厂商的原生技能、长期记忆及会话验收依然通过 `agent-verify` 单独记录。 [豆包插件打包文档](https://open.doubao.com/apps-plugin/docs/release/package-and-submit)
