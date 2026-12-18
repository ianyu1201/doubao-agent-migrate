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

- **只读源目录**：仅只读访问 `~/.workbuddy` 下的固定非会话路径（`skills/`、`connectors/skills/`、`memory/*.md`、`SOUL.md`、`app/app-config.json`、`connectors/{<uuid>,default}/mcp.json`）；绝不修改或删除任何 WorkBuddy 文件，拒绝符号链接越界，不写本地豆包 Profile 或数据库。
- **不碰会话数据**：**严禁读取** `workbuddy.db`、`sessions/`、`projects/**/*.jsonl` 等会话数据库或事件流；本技能不导出历史会话（`asset_type=6`）与项目（`5`），不处理增量游标 `next_cursor`。用户要求迁移历史对话时，明确说明需走豆包官方客户端「数据导入与同步」或「AI资产导入豆包」插件。
- **不逆向、不私传**：不联网、不上传、不猜测豆包内部 AGW 接口、不使用 `curl` 或浏览器自动化携带 Cookie 模拟导入、不扫描或落盘 `pc_uuid`。
- **零正文泄露**：**严禁**在对话回复、终端日志或报告中打印记忆正文、`SOUL.md` 正文、`customPrompt` 正文、MCP URL、Headers、Token 或云上传 URL；只汇报资产名称、条数、输出路径、SHA-256 与跳过/错误原因。
- **MCP 协议边界**：豆包契约仅接收 streamable HTTP MCP（只导出 `name` 与 `url`）；遇到 stdio/本地命令型条目时，MCP 集合整体报错并停止该集合导出（不产出半成品），其他资产不受影响。
- **技能云上传边界**：JSONL 中的 `skill` 记录要求真实客户端云上传返回的 `zip_url`；本地导出阶段**只生成 `workbuddy-skills.zip`，不写 `skill` JSONL 记录，严禁写空字符串或占位 URL**。

## 标准操作流程

设脚本路径为本技能目录下的 `scripts/wb_export.py`（与本 `SKILL.md` 同级）。执行前先用本 `SKILL.md` 所在的真实目录定位脚本路径，不要假设当前工作目录。

### 1. 只读盘点

```bash
/usr/bin/python3 "<技能目录>/scripts/wb_export.py" discover --json
```

用中文向用户清晰汇总：
- 发现的技能名称与来源（区分 `user` 用户技能与 `connector` 连接器技能，提示是否存在跨根目录重名）；
- `memory/*.md` 经验记忆文件数量、是否存在 `SOUL.md` 偏好文件；
- `personalization.customPrompt` 自定义指令状态（仅报是否存在与字符数，不报正文）；
- `connector-*` 连接器技能与 MCP 配置文件数量。

缺失项属于常见正常情况（后续记为 `skipped`），不要描述为故障。

### 2. 预览与确认导出范围

默认导出全部四类非会话资产：`skill,memory,handbook,mcp`。可按用户意愿裁剪：
- `--only skill,memory`：只导指定类别（可选 `skill,memory,handbook,mcp`）；
- `--memory-partition all|experience|preference`：只导经验记忆（`type=2`）或偏好记忆（`type=1`）；
- `--select-skill 名称`（可重复）：只导指定技能目录；若跨 `skills/` 与 `connectors/skills/` 重名，必须加 `--skill-root user|connector` 消歧；
- `--select-mcp 名称`（可重复）：只导指定连接器 MCP；
- `--out DIR`：指定仓库外的私有输出目录（未指定时默认新建 `~/Downloads/wb2doubao-export-时间戳`；**禁止写入代码仓库或 `~/.workbuddy` 内**）。

可先运行 `--dry-run` 预检冲突：

```bash
/usr/bin/python3 "<技能目录>/scripts/wb_export.py" export --out "$OUT_DIR" --dry-run --json
```

向用户展示导出计划（选中类别、具体技能/MCP 名称、输出目录、是否涉及覆盖），**获得用户明确确认后**再执行实际写入。

### 3. 执行本地导出

```bash
/usr/bin/python3 "<技能目录>/scripts/wb_export.py" export --out "$OUT_DIR" --json
```

退出码语义：
- `0`：所选资产导出完成（缺失/空文件已记录在 `skipped` 中）；
- `2`：命令参数错误；
- `3`：目标分区/ZIP 已存在冲突、源 JSON 损坏、跨根重名未消歧、stdio MCP 不支持或无任何非空可导出资产；
- `4`：安全策略拒绝（如符号链接、上级跳转或输出目录位于代码仓库内）。

当返回 `3` 时，其余已成功写入并通过校验的产物仍可使用。根据 `errors` 与 `skipped` 向用户说明原因；**未经用户明确同意，严禁自动追加 `--overwrite` 重跑**。仅在用户确认替换已有同分区记录或同名 ZIP 后，才允许执行：

```bash
/usr/bin/python3 "<技能目录>/scripts/wb_export.py" export --out "$OUT_DIR" --overwrite --json
```

### 4. 结构与契约校验

```bash
/usr/bin/python3 "<技能目录>/scripts/wb_export.py" validate --dir "$OUT_DIR" --json
```

确认 `ok: true`（JSONL 满足无 BOM UTF-8、LF 结尾、紧凑单行对象、单例/分区唯一性与字段白名单；ZIP 顶层包含每个技能的 `<技能名>/SKILL.md` 且不含 `.DS_Store` / `__MACOSX`；产物哈希与 `export-report.json` 一致）。校验未通过前不得向用户宣称迁移包可用。

### 5. 完成导入豆包收尾（按宿主能力自动分流）

先查看导入指引：

```bash
/usr/bin/python3 "<技能目录>/scripts/wb_export.py" guide
```

必须明确区分 **“本地导出完成 ≠ 已导入豆包工作”**，并按当前宿主环境选择以下收尾路径：

1. **当前运行在豆包客户端且具备「AI资产导入豆包」插件 + 云文件上传能力时**：
   - 先预检客户端上下文中是否存在名为 `AI资产导入豆包` 的插件；若未安装，提示 `请先安装【AI资产导入豆包】插件后重试。` 并转入下方路径 2 或 3，绝不伪造调用；
   - 若存在 `workbuddy-skills.zip`，调用豆包客户端云文件上传能力上传该 ZIP，拿到真实非空 URL 后执行原子写入并复验（脚本不会在日志中打印该 URL）：
     ```bash
     /usr/bin/python3 "<技能目录>/scripts/wb_export.py" record-skill-url \
       --dir "$OUT_DIR" --zip-url "$UPLOADED_ZIP_URL" --json
     /usr/bin/python3 "<技能目录>/scripts/wb_export.py" validate --dir "$OUT_DIR" --json
     ```
   - 调用客户端云文件上传能力上传通过校验的 `workbuddy-import.jsonl` 取得 `asset_url`，由豆包客户端上下文读取 `pc_uuid`（不打印、不落盘），以 `source_product=105`、本次实际导出的 `asset_types`（技能 `1`、MCP `2`、指令 `3`、记忆 `4`）、`session_url_list=[]`、`next_asset_cursors=[]` 调用 `AI资产导入豆包` 完成最终落库。
2. **豆包工作原生 UI 通道**：打开豆包工作 `设置 → 数据管理 → 数据导入与同步`（若已支持识别 WorkBuddy 则按界面导入，或点击「导入其他 AI 应用 → 去对话中导入」）。
3. **手动兜底（无插件或外部终端运行）**：解压 `workbuddy-skills.zip` 按技能导入豆包「插件·技能·连接器」；由用户本人审阅 `workbuddy-import.jsonl` 后复制记忆与自定义指令；在豆包连接器/MCP 设置中重新填写 HTTP MCP 地址并完成业务授权。

## 输出目录结构

```text
$OUT_DIR/
├── workbuddy-skills.zip      # 选中技能目录直接位于 ZIP 根（<名称>/SKILL.md）
├── workbuddy-import.jsonl    # memory / agents_md / mcp 契约记录
└── export-report.json        # SHA-256、计数、skipped 与 errors（不含正文与 URL）
```

详细字段规范与冲突语义见 [references/contract.md](references/contract.md)。
