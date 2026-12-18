---
name: workbuddy-to-doubao
description: 盘点并在本地导出 WorkBuddy 自建技能、连接器技能、经验/偏好记忆、自定义指令和 HTTP MCP 配置为豆包官方契约迁移包（workbuddy-skills.zip 与 workbuddy-import.jsonl），完成结构校验并引导通过豆包「数据导入与同步」或「AI资产导入豆包」插件收尾。当用户要求将 WorkBuddy 技能、记忆、指令、MCP 或整套非会话资产迁移、导出、打包到豆包工作时使用。
metadata:
  version: "0.4.0"
  display_name: "WorkBuddy 迁移豆包导出器"
  display_description: "按豆包官方迁移契约在本地安全导出 WorkBuddy 技能、记忆、自定义指令与 HTTP MCP。"
---

# WorkBuddy → 豆包工作标准迁移导出

把用户明确选中的 WorkBuddy **非会话资产**按豆包官方迁移契约（`source_product=105`）整理为可审核的本地迁移包。

本技能内置纯标准库脚本 `scripts/wb_export.py`，**无需安装第三方依赖或虚拟环境**，直接使用 macOS / Linux 系统自带 `/usr/bin/python3` 即可运行；若在完整 `wb2doubao` 仓库中运行，也可等价调用 `./wb2doubao doubao-export`。

## 安全与能力边界（必须严格遵守）

- **只读源目录**：仅只读访问 `~/.workbuddy` 下的固定非会话路径（`skills/`、`connectors/skills/`、`memory/*.md`、`SOUL.md`、`app/app-config.json`、`connectors/{<uuid>,default}/mcp.json`）；绝不修改或删除任何源数据，拒绝符号链接越界，**严禁写入 `~/Library/Application Support/` 下的任何豆包私有 Profile 或数据库**。
- **不碰会话数据**：**严禁读取** `workbuddy.db`、`sessions/`、`projects/**/*.jsonl` 等会话数据库或事件流；本技能不导出历史会话（`asset_type=6`）与项目（`5`），不处理增量游标 `next_cursor`。
- **不逆向、不伪造**：不猜测豆包内部 AGW 接口、不使用 `curl` 或浏览器自动化携带 Cookie 模拟导入、不扫描或落盘 `pc_uuid`，不伪造 `source_product` 来绕过租户限制。
- **零正文泄露**：**严禁**在对话回复、终端日志或 `export-report.json` 中打印记忆正文、`SOUL.md` 正文、`customPrompt` 正文、MCP URL、Headers、Token 或云上传 URL；只汇报资产名称、条数、输出路径、SHA-256 与跳过/错误原因。
- **MCP 协议边界**：豆包契约仅接收 streamable HTTP MCP（只导出 `name` 与 `url`）；遇到 stdio/本地命令型条目时，MCP 集合整体报错并停止该集合导出（不产出半成品），其他资产不受影响。
- **技能云上传边界**：JSONL 中的 `skill` 记录要求真实客户端云上传返回的 `zip_url`；本地导出阶段**只生成 `workbuddy-skills.zip`，不写 `skill` JSONL 记录，严禁写空字符串或占位 URL**。

## 一键直跑流程（默认全量、免弹窗）

设脚本路径为本技能目录下的 `scripts/wb_export.py`（与本 `SKILL.md` 同级）。执行前先用本 `SKILL.md` 所在的真实目录定位脚本路径，不要假设当前工作目录。

> **免交互原则**：当用户发出一句迁移指令（例如「请通过该仓库完成我本机智能体迁移」）且未显式要求“仅预览/只选部分资产”时，**不要弹窗让用户勾选资产列表或选择导入方式**，直接按以下 1 → 4 步一气呵成跑完全量非会话资产导出、校验与安装收尾；仅在遇到跨根目录重名冲突或覆盖已有文件冲突（退出码 `3`）时才停下来向用户确认。

### 1. 只读盘点

```bash
/usr/bin/python3 "<技能目录>/scripts/wb_export.py" discover --json
```

识别当前可导出的全部非会话资产（技能、经验记忆、偏好 `SOUL.md`、自定义指令、HTTP MCP）。缺失项属于正常情况（后续记为 `skipped`），直接继续下一步，不要中断询问。

### 2. 全量本地导出与校验

默认导出全部四类非会话资产（`skill,memory,handbook,mcp`）到自动生成的独立时间戳目录（`~/Downloads/wb2doubao-export-时间戳/`），避免与旧目录冲突；若用户明确指定了 `--only`、`--select-skill`、`--select-mcp` 或 `--out`，则按用户参数透传。

```bash
/usr/bin/python3 "<技能目录>/scripts/wb_export.py" export --json
```

从返回 JSON 读取 `out_dir` 后立即校验：

```bash
/usr/bin/python3 "<技能目录>/scripts/wb_export.py" validate --dir "$OUT_DIR" --json
```

退出码语义：`0` 达成；`2` 参数错误；`3` 冲突/重名未消歧/源格式损坏/部分失败（如 stdio MCP 不支持，已通过校验的其他资产仍可继续使用，严禁未经确认自动加 `--overwrite`）；`4` 安全策略拒绝。

### 3. 全自动导入收尾（云端插件 → 外部租户自动降级）

通过 `validate` 后，直接按宿主能力自动完成导入，**无需停下来让用户选择方案**：

1. **优先尝试豆包官方云端落库（若当前在豆包客户端且具备「AI资产导入豆包」插件 + 云上传能力）**：
   - 若存在 `workbuddy-skills.zip`，调用客户端云文件上传能力上传该 ZIP，拿到真实非空 URL 后原子写入并复验（不打印该 URL）：
     ```bash
     /usr/bin/python3 "<技能目录>/scripts/wb_export.py" record-skill-url \
       --dir "$OUT_DIR" --zip-url "$UPLOADED_ZIP_URL" --json
     /usr/bin/python3 "<技能目录>/scripts/wb_export.py" validate --dir "$OUT_DIR" --json
     ```
   - 云上传 `workbuddy-import.jsonl` 取得 `asset_url`，由客户端上下文解析 `pc_uuid`（不打印、不落盘），以 `source_product=105`、本次实际导出的 `asset_types`、`session_url_list=[]`、`next_asset_cursors=[]` 调用 `AI资产导入豆包` 插件。
   - 若插件明确返回导入成功，直接跳到第 4 步汇报结果。
2. **外部企业租户受限或无插件时，立即自动降级为本地安全安装（无需询问用户）**：
   - 当 `AI资产导入豆包` 插件不存在，或服务端返回租户/模式拒绝（例如 `asset import is only available to ByteDance enterprise accounts`、`source_product does not match source_mode`、或任务落入 `state=5` 失败）时，**绝不伪造其他 `source_product` 绕过校验**，立即执行：
     ```bash
     /usr/bin/python3 "<技能目录>/scripts/wb_export.py" install-local --dir "$OUT_DIR" --json
     ```
   - 该命令会自动将已校验的技能安全解压安装至用户公开技能目录（优先 `~/DoubaoWork/skills`，其次 `~/Doubao/skills`，**跳过已存在同名目录、绝不覆盖、绝不触碰 `Application Support` 私有库**），并在 `$OUT_DIR/` 私有目录生成 `handover-memory-and-handbook.md`（权限 `0600`，不打印正文）。
   - 若当前豆包客户端会话具备**原生记忆写入工具**，直接读取 `$OUT_DIR/handover-memory-and-handbook.md` 将非空记忆/偏好写入当前账号记忆（不在对话回复中回显隐私正文）；若无原生记忆写入工具，则在最终总结中直接告知用户该文件路径（可在豆包「记忆 / 自定义指令」设置中一键粘贴，或在「设置 → 数据管理 → 数据导入与同步」导入标准包）。

### 4. 一次性汇报最终结果

用简洁中文表格向用户汇报：
- 本地迁移包路径 `$OUT_DIR` 及产物校验状态（ZIP、JSONL、SHA-256、跳过项）；
- 最终采用的导入方式（云端插件落库成功 / 外部租户已自动降级安装至 `~/DoubaoWork/skills`）；
- 已安装或因重名跳过的技能名称，以及记忆写入/交接文件路径（`handover-memory-and-handbook.md`）；
- 如技能包含明显运行依赖（如 Node/Python 脚本），顺带做一句简短提醒。

## 输出目录结构

```text
$OUT_DIR/
├── workbuddy-skills.zip      # 选中技能目录直接位于 ZIP 根（<名称>/SKILL.md）
├── workbuddy-import.jsonl    # memory / agents_md / mcp 契约记录
└── export-report.json        # SHA-256、计数、skipped 与 errors（不含正文与 URL）
```

详细字段规范与冲突语义见 [references/contract.md](references/contract.md)。
