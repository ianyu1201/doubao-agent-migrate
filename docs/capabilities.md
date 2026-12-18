# 产品能力与本机证据

2026-12-17 在 macOS Apple Silicon 做只读探测。正常迁移仅处理用户指定来源。用 `./wb2doubao doctor --probe-lark --probe-codebuddy --json` 可以复现本机的进程级探测，也可用 `--out DIR` 保存到新的私有目录。

| 产品 | 本机证据 | 下一步 |
| --- | --- | --- |
| WorkBuddy | 桌面 5.13.1，Bundle ID 已匹配，自建技能候选路径存在。仅检查路径存在性 | 选中本机自建技能目录或已审核的 ZIP。记忆、会话、专家、计划和连接器可补交脱敏资产 |
| CodeBuddy Code | WorkBuddy 内置命令读取到 2.185.0。独立命令在当前 PATH 未找到 | Open API 支持授权场景的部分云端任务和会话能力。既有 WorkBuddy 账号资产的批量导出动作未获验证 |
| 豆包工作 | 桌面 2.40.21，Bundle ID 已匹配。官方技能规范要求 ZIP 根部有 SKILL.md | 在指定身份确认导入入口，核对版本，再用新会话试跑。当前无实机导入、回读、记忆写入或定时写入证据 |
| 豆包 CLI、豆包 Dev CLI | 当前 PATH 未找到 `doubao`、`doubao-cli`、`dbx` | 已验证的官方自动导入或 CLI 模型试跑通道待发现。Dev CLI 属开放平台工程发布链路 |
| 飞书 CLI | 1.0.100，通过固定命令 `lark-cli schema calendar.calendars.list` 读取并校验本地动作 schema | 测试范围只含本机定义，业务数据权限需要独立授权 |
| 厂商 MCP | 未配置本次可信厂商服务及范围 | 有对应业务时逐一核对方向与权限。本工具 stdio 仅通过本地测试客户端验证 |

相关公开资料  
[WorkBuddy 官方 FAQ](https://www.workbuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/FAQ) · [WorkBuddy Open API](https://open.workbuddy.cn/docs/openapi) · [WorkBuddy 连接器](https://open.workbuddy.cn/docs/connector) · [豆包技能接入](https://open.doubao.com/document/doubao-developer-guide/skill-integration-guide) · [豆包 Dev CLI](https://open.doubao.com/document/plugin-docs-center/build/prepare-dev-env-dbx-cli) · [飞书 CLI](https://open.feishu.cn/document/mcp_open_tools/feishu-cli-let-ai-actually-do-your-work-in-feishu)

后续本机整套 Agent 盘点和豆包 CLI 2.40.2 发行验证见 [整套 Agent 迁移](agent-migration.md)。公开帮助中的命令存在性与目标实际导入分别记录。
