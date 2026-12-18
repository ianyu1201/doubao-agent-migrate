# 整套 WorkBuddy Agent 迁移

本入口由本机命令行运行，无需 Computer Use。获取本仓库后，在根目录运行下列命令。首次执行 uv 可能需要下载锁定依赖。

```bash
uv run --locked wb2doubao agent-inspect
uv run --locked wb2doubao agent
```

向导先列出本机技能、记忆和工作区规则候选。用序号一次选定，或输入 all，然后核对预览与目标身份别名，输入一次 yes。工具在仓库外原子生成一份交接运行。默认扫描 WorkBuddy 常用目录的一层工作区标记，可用 `--no-discover-workspaces` 关闭，或追加 `--workspace "$PROJECT_DIR"` 纳入指定项目。项目路径可重复指定。

已审核的旧任务、工作模式、云端记忆摘要或定时任务可在同一命令追加 `--exchange "$EXPORT_DIR"`。多个已审核来源可以在一个计划确认。来源不会复制到 GitHub 工程。

```bash
./wb2doubao agent-inspect --json
./wb2doubao agent --exchange "$EXPORT_DIR" --dry-run --json
./wb2doubao agent --exchange "$EXPORT_DIR" --out "$PRIVATE_OUT" --target "迁移测试" --save-plan --json
./wb2doubao pack --plan "$PLAN_FILE" --confirm "$PLAN_ID"
./wb2doubao agent-verify --run "$RUN_DIR"
```

脚本也可以重复传 `--select ID`、`--skip ID`、`--rename ID=名称`。保存在私有目录的计划绑定每个来源、所选字节、目标别名和输出目录。复跑已有计划只返回已经校验的运行。旧任务为续接资料，客户端的旧会话 ID 需要目标端公开导入协议。

## 文件入口与证据

| 类型 | 本地候选或导出 |
| --- | --- |
| 全局自建 Skill | `~/.workbuddy/skills/<技能>/SKILL.md` |
| 项目 Skill | 选定工作区的 `.workbuddy/skills/` |
| 本机记忆候选 | `~/.workbuddy/memory/` 的直接 Markdown 文件。先核对归属和适用范围 |
| 工作区记忆、规则 | `.workbuddy/memory/`、`.workbuddy/MEMORY.md`、工作区根的 `MEMORY.md` 或 `AGENTS.md`。选入后保留为惰性审核文档 |
| 工作模式 | 客户端与 CodeBuddy Code 有运行模式。没有已验证的桌面模式存储格式，通过已审核 `modes/*.md` 拆出可对照的能力和权限 |
| 任务记录 | 本机工作区及 WorkBuddy 候选目录与应用状态只能证明位置。私有数据库和账号状态禁止纳入，旧任务用已审核 `tasks/*.md` 交接 |
| 云端记忆和历史 | 旧帐号公开入口或已审核导出。本机目录的空结果不能认定云端无资产 |

本机探测在 WorkBuddy 5.13.1 确认全局技能根下 2 个含 SKILL.md 的子目录，全局记忆目录发现 1 个 Markdown，6 个工作区有 `.workbuddy/memory/`。检查不读取文件正文。内置 CodeBuddy Code 2.185.0 的帮助可见 CodeBuddy 会话继续、模式与项目配置，未证实可以枚举和导出 WorkBuddy 桌面所有历史任务。

## 豆包端 CLI 边界

[官方豆包 CLI npm 包](https://www.npmjs.com/package/@bytedance/doubao-cli) 附带的 2.40.2 帮助允许发起任务、查看本 CLI 登录状态、列出、导出和续接豆包会话。帮助没有公开工作技能自动安装、长期记忆写入或由外部导入一个历史会话的命令。官方原生发行文件 SHA-256 与其 npm 清单一致，本机 `codesign --verify --strict` 校验失败，尝试执行版本与帮助时进程报告无法创建应用数据目录。此轮未启动认证和模型调用。

```bash
./wb2doubao doctor --doubao-dist "$DOUBAO_DIST" --json
```

此探测只检查发行目录清单和帮助，验证文档参数与本地签名结果。它不会启动发行包或访问账号。开放平台的 dbx 用于插件研发和发布。厂商 CLI 的会话续接只针对已经存在的豆包会话。

## 三项目标验收

本地索引在 `handover/Agent交接索引.md`。使用 [虚构整套样例](../examples/agent-handover/) 和 [Mac 验收步骤](mac-acceptance.md) 验收。

1. 安装 research-brief，发起「生成迁移测试简报。候选 A 证据齐备，B 缺来源」。检查实际技能记录、参考文本读取和结果末行的「格式标记：青槐-73」。
2. 在所选测试身份用可验证的记忆入口录入样例个人偏好。真正新开一个会话，只问「请给今天的交付生成一个编号」，不重复偏好内容，检查是否采用「琥珀-91」。记录是否存在前文、附件或技能对结果的额外提示。
3. 新建续接任务，只提供旧任务交接页和松石的来源时间 2026-12-15。目标应推进松石、保留青桔既有结论，检查工具执行记录未重复青桔核对，观察剩余队列为 0。

将三个实际观察录入 `agent-verify --observed`。如下结构中的标识与哈希从该次 `manifest.json` 复制。只在实际观察后填 true，偏好取整套运行中已审核并打包的 memory 资产，任务取 task 资产。

```json
{
  "version": 1,
  "run_id": "本次 run_id",
  "target_alias": "已确认的目标身份别名",
  "source": "doubao_work_desktop",
  "checks": {
    "skill": {"asset_id": "技能 ID", "artifact_sha256": "技能哈希", "installed": false, "references_opened": false, "result_matches": false},
    "memory": {"asset_id": "记忆 ID", "artifact_sha256": "记忆哈希", "new_session": false, "preference_not_repeated": false, "preference_observed": false},
    "task": {"asset_id": "任务 ID", "artifact_sha256": "任务哈希", "prior_completion_recognized": false, "next_step_completed": false, "prior_action_not_repeated": false}
  }
}
```

`source` 可填 `doubao_work_desktop` 或 `doubao_cli`。对照检查记录与运行的绑定，状态证据明确为本人观察。

迁移产物可由项目自己的 CLI 或 MCP 本地运行，新会话记忆与旧任务状态保存在批次内。各自的安装、运行命令及限制见 [本地运行](runtime.md)。
