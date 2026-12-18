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

- **只读源目录**：仅只读访问 `~/.workbuddy` 下的固定非会话路径（`skills/`、`connectors/skills/`、`memory/*.md`、`SOUL.md`、`app/app-config.json`、`connectors/{<uuid>,default}/mcp.json`）；绝不修改或删除任何源数据，拒绝符号链接越界，**严禁写入 macOS `Application Support` 或 Windows `AppData` 下的任何豆包私有 Profile 或数据库**。
- **自动剔除可再生缓存**：打包技能时内置过滤浏览器与依赖运行态缓存（如 `.edge-profile/`、`.cache/`、`node_modules/`、`__pycache__/`、`.venv/`、`Cache/`、`GPUCache/`、`*.pyc`、`*.pma`），保留真实源码、脚本与业务模板（单文件默认支持至 16 MiB）。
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

### 2. 全量导出至系统临时目录并校验

在一键迁移模式下，将中间迁移包写入系统临时目录（**不要写入当前会话工作区或 `~/Downloads/`**，避免向用户输出多余文件卡片）；仅当用户显式指定 `--out` 或明确要求“只要导出包”时才写入指定目录。

```bash
TMP_OUT="$(mktemp -d /tmp/doubao-migrate.XXXXXX)"
/usr/bin/python3 "<技能目录>/scripts/wb_export.py" export --out "$TMP_OUT" --json
/usr/bin/python3 "<技能目录>/scripts/wb_export.py" validate --dir "$TMP_OUT" --json
```

退出码语义：`0` 达成；`2` 参数错误；`3` 冲突/重名未消歧/源格式损坏/部分失败（如 stdio MCP 不支持，已通过校验的其他资产仍可继续使用，严禁未经确认自动加 `--overwrite`）；`4` 安全策略拒绝。

### 3. 全自动导入收尾并清理临时文件（零弹窗、不交付文件卡片）

通过 `validate` 后，直接按宿主能力完成迁移收尾，**不要停下来让用户选择方案，不要额外生成或打开任何 Markdown 文档**：

1. **优先尝试豆包官方云端落库（若当前在豆包客户端且具备「AI资产导入豆包」插件 + 云上传能力）**：
   - 若存在 `workbuddy-skills.zip`，云上传该 ZIP 后执行 `record-skill-url` 与 `validate`（不打印 URL）；
   - 云上传 `workbuddy-import.jsonl` 取得 `asset_url`，由客户端上下文解析 `pc_uuid`（不打印、不落盘），以 `source_product=105` 调用插件落库。
2. **外部企业租户受限或无插件时的自动收尾**：
   - 当插件不可用或服务端返回租户受限（如 `asset import is only available to ByteDance enterprise accounts` / `source_product does not match` / `state=5`）时，**绝不伪造 `source_product`**：
     - **记忆与自定义指令**：读取 `$TMP_OUT/workbuddy-import.jsonl`，先**脱敏过滤**其中的 API Key、Token、密码、邮箱与明显过期的旧设备路径，与当前豆包已有记忆去重后，通过豆包原生长期记忆能力写入稳定规则（不在对话中打印隐私正文）；若记忆服务提示**已达到偏好容量上限**，**严禁删除或覆盖用户已有记忆**，可将脱敏提炼后的稳定规则写入目标技能目录下的 `workbuddy-memory-handover/SKILL.md` 兜底，并在汇报中一句话说明。
     - **技能**：若本机已安装并登录官方 `dbx` CLI，优先通过插件预览注册到当前账号使新会话自动加载；否则执行 `install-local --dir "$TMP_OUT" --json`。
3. **静默清理中间临时目录**：
   - 只要用户没有显式要求保留或导出本地包，完成后立即执行 `rm -rf "$TMP_OUT"` 清理临时 ZIP/JSONL/回执文件。

### 4. 极简纯文本汇报（严禁交付 ZIP / JSON 文件卡片）

**硬性要求**：
- **禁止**在聊天界面交付、附带、挂载或打开任何 `.zip`、`.json`、`.jsonl`、`.md` 文件（严禁把 `workbuddy-skills.zip`、`export-report.json` 等作为交付文件卡片展示给用户），除非用户明确要求留档文件。
- 仅输出 **3~5 行简洁纯文本** 告诉用户迁移已完成以及迁移了多少内容（例如：已写入 X 条长期记忆、已迁移 Y 个技能、跳过 Z 项缺失配置），不展开技术过程、哈希值或长篇表格。

## 输出目录结构

```text
$OUT_DIR/
├── workbuddy-skills.zip      # 选中技能目录直接位于 ZIP 根（<名称>/SKILL.md）
├── workbuddy-import.jsonl    # memory / agents_md / mcp 契约记录
└── export-report.json        # SHA-256、计数、skipped 与 errors（不含正文与 URL）
```

详细字段规范与冲突语义见 [references/contract.md](references/contract.md)。
