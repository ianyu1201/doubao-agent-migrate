# 豆包官方迁移契约本地导出（WorkBuddy `source_product=105`）

本通道按照豆包公开迁移契约（上游参考：`migrate-doubao-assets`，`source_product=105`），将本机 `~/.workbuddy` 中的**非会话资产**只读导出为豆包迁移包格式，并内置独立零依赖技能目录 `skills/workbuddy-to-doubao/`，方便用户在豆包或其他本地 Agent 宿主中通过一句简单指令驱动完整导出与校验。

> **重要边界：本地导出成功 ≠ 已导入豆包工作。**
> 本命令仅在仓库外的私有输出目录中生成并校验本地迁移包，不读取会话数据库、不联网上传、不写入本地豆包 Profile，也不会伪造客户端云上传的 `zip_url` 或插件回执。

## 支持范围与排除边界

| 资产类别（`asset_type`） | WorkBuddy 源路径 | 本地导出产物 | 说明与过滤规则 |
| --- | --- | --- | --- |
| 技能（`1`） | `~/.workbuddy/skills/<名称>/SKILL.md`<br>`~/.workbuddy/connectors/skills/<名称>/SKILL.md` | `workbuddy-skills.zip` | 每个选中技能直接位于 ZIP 根（`<名称>/SKILL.md`），排除 `.DS_Store`、`__MACOSX/`；跨两根目录大小写重名时须用 `--skill-root user\|connector` 消歧。本地阶段**不写** `skill` JSONL 记录 |
| 连接器 MCP（`2`） | `connectors/skills/connector-*` 推导键 `connector:<name>`，查 `connectors/<uuid>/mcp.json` 与 `connectors/default/mcp.json` | `workbuddy-import.jsonl`（`item_type="mcp"`） | 唯一 GUID 配置优先于 `default/mcp.json`，多 GUID 同时命中报歧义；仅支持 streamable HTTP（只保留 `name` 与 `url`，剥离 headers/token）；含 stdio 本地命令型条目时 MCP 集合整体停止，不写半成品 |
| 自定义指令（`3`） | `~/.workbuddy/app/app-config.json` → `personalization.customPrompt` | `workbuddy-import.jsonl`（`item_type="agents_md"`，单例） | 字段缺失或空字符串记为 `skipped`；JSON 非法或非字符串值报错停止该项，不从其他字段推断 |
| 记忆（`4`） | 经验：`~/.workbuddy/memory/*.md`（直接文件、精确小写 `.md`）<br>偏好：`~/.workbuddy/SOUL.md` | `workbuddy-import.jsonl`（`item_type="memory"`，`type=2` 经验 / `type=1` 偏好） | 按文件名排序、严格 UTF-8 解码，仅空字符串 `""` 跳过，原样保留空白与换行，不拼接拆分、不写入源文件名 |
| 项目（`5`）与历史会话（`6`） | `workbuddy.db`、`sessions/`、`projects/**/*.jsonl` | **明确不覆盖** | 工具严禁打开会话数据库或对话事件流，不导出历史会话与增量游标 `next_cursor` |

每次导出同时生成 `export-report.json`，记录产物文件名、SHA-256、各分区记录条数、`skipped` 与 `errors` 原因，**不包含任何记忆正文、指令正文、MCP URL 或凭证**。

## 命令行用法

在仓库根目录可直接通过 `./wb2doubao doubao-export` 执行（默认输出至 `~/Downloads/wb2doubao-export-时间戳`，也可通过 `--out` 指定仓库外的私有目录）：

```bash
# 1. 只读盘点本机可导出的非会话资产（不打印任何正文）
./wb2doubao doubao-export discover --json

# 2. 预览导出计划与潜在冲突（不创建目录或写入文件）
./wb2doubao doubao-export export --out "$HOME/Downloads/wb-export" --dry-run --json

# 3. 正式导出本地 ZIP 与 JSONL 迁移包
./wb2doubao doubao-export export --out "$HOME/Downloads/wb-export" --json

# 4. 校验已生成目录的 JSONL 结构、分区约束、ZIP 顶层布局与报告哈希
./wb2doubao doubao-export validate --dir "$HOME/Downloads/wb-export" --json

# 5. 查看后续导入豆包工作的官方通道与手动兜底步骤
./wb2doubao doubao-export guide
```

### 常用筛选与分区覆盖参数

- `--only skill,memory,handbook,mcp`：限定本次导出的资产子集；
- `--memory-partition all|experience|preference`：仅导出或替换经验记忆（`type=2`）或偏好记忆（`type=1`）；
- `--select-skill 名称`（可重复）与 `--skill-root user|connector`：按名称筛选技能或消解跨根重名；
- `--select-mcp 名称`（可重复）：按 `connector-*` 目录名或推导后的 MCP 名称筛选服务；
- `--overwrite`：目标目录中已存在同名 `workbuddy-skills.zip` 或 JSONL 中已存在同类型/同记忆分区记录时，默认返回退出码 `3` 且不改动原文件；显式确认后加 `--overwrite` 才在原位整体替换目标集合/分区，其余类型和另一记忆分区的原始行字节级保持不变。

## 独立零依赖 Skill 使用方式

仓库 `skills/workbuddy-to-doubao/`（以及 `python3 scripts/build_release.py` 生成的 `workbuddy-to-doubao-<版本>-skill.zip`）包含顶层 `SKILL.md`、`references/contract.md` 和纯标准库脚本 `scripts/wb_export.py`。

无需安装 `uv` 或第三方 Python 包，解压到技能目录后，Agent 宿主可直接用系统自带 `/usr/bin/python3` 调用：

```bash
/usr/bin/python3 "<技能目录>/scripts/wb_export.py" discover --json
/usr/bin/python3 "<技能目录>/scripts/wb_export.py" export --out "$OUT_DIR" --json
/usr/bin/python3 "<技能目录>/scripts/wb_export.py" validate --dir "$OUT_DIR" --json
```

用户只需在支持本地 Skill 的 Agent 中说一句：“请按 `workbuddy-to-doubao` 技能盘点并导出我的 WorkBuddy 技能和记忆迁移包”，即可按“只读盘点 → 确认范围 → 本地导出 → 结构校验 → 导入指引”五步完成准备。

## 导入豆包工作的三条收尾路径

本地包通过 `validate` 后，按当前客户端能力选择收尾方式：

1. **官方 UI 通道（优先）**：打开豆包工作 `设置 → 数据管理 → 数据导入与同步`。若客户端已支持识别 WorkBuddy，优先走原生界面导入；若显示「导入其他 AI 应用 → 去对话中导入」，进入官方导入对话。
2. **官方「AI资产导入豆包」插件通道**：仅当豆包客户端会话中已安装并启用 `AI资产导入豆包` 插件时，由客户端云文件上传能力先上传 `workbuddy-skills.zip` 并将返回的真实非空 `zip_url` 写入 `skill` 单例记录，再校验上传 `workbuddy-import.jsonl` 作为 `asset_url`，由客户端上下文解析 `pc_uuid` 后以 `source_product=105` 调用插件完成落库。**若插件未安装或不可用，必须停止自动导入，不得用其他插件、本地数据库写入或逆向接口替代。**
3. **手动兜底通道（插件不可用时）**：
   - **技能**：将 `workbuddy-skills.zip` 解压出各个 `<技能名>/` 目录（或使用 `./wb2doubao migrate` 生成单技能 ZIP），在豆包工作「插件·技能·连接器」中本地导入；
   - **记忆与自定义指令**：由用户本人打开本地 `workbuddy-import.jsonl` 核对内容后，复制到豆包对应的记忆或自定义指令设置；
   - **连接器 MCP**：在豆包连接器/MCP 设置中重新填写 HTTP 服务地址并完成业务系统授权。
