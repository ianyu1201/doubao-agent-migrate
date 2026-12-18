# 豆包迁移包契约参考（WorkBuddy `source_product=105`）

本文档整理自豆包官方开源迁移技能 `migrate-doubao-assets`（上游仓库：`https://github.com/Xcoder-xx/migrate-doubao-assets`）的公开协议规范，供 `wb2doubao doubao-export` 与 `scripts/wb_export.py` 实现及人工核对使用。

当前仅覆盖 **WorkBuddy 非会话资产**：技能归档（`1`）、连接器 HTTP MCP（`2`）、自定义指令/手册（`3`）、经验与偏好记忆（`4`）。不覆盖项目（`5`）、历史会话（`6`）及增量游标。

## 1. 产品与资产标识

- **来源产品编号**：`source_product = 105`（WorkBuddy；不混入其他来源产品）。
- **资产类型编号（`asset_types`）**：
  - `1`：技能（Skills）
  - `2`：MCP 服务（MCP servers）
  - `3`：手册 / 自定义指令（Handbooks / `agents_md`）
  - `4`：记忆（Memories，含 `type=1` 用户偏好与 `type=2` 经验记忆）
  - `5`：项目（Projects，本工具不导出）
  - `6`：历史会话（Sessions，本工具不导出）

## 2. WorkBuddy 源路径映射（macOS `~/.workbuddy`）

| 资产类别 | 源路径 | 提取与过滤规则 |
| --- | --- | --- |
| 用户技能 | `~/.workbuddy/skills/<名称>/SKILL.md` | 仅直接子目录且含顶层常规文件 `SKILL.md` |
| 连接器技能 | `~/.workbuddy/connectors/skills/<名称>/SKILL.md` | 同上；`connector-` 前缀目录同时用于推导 MCP 服务键 |
| 经验记忆 | `~/.workbuddy/memory/*.md` | 仅直接常规文件、扩展名精确小写 `.md`，按文件名排序；严格 UTF-8 解码，仅空字符串 `""` 跳过，不裁剪、不改换行、不拼拆、不保留源文件名 |
| 偏好记忆 | `~/.workbuddy/SOUL.md` | 严格 UTF-8 读取整文件为 1 条记录；不存在或空字符串则跳过 |
| 自定义指令 | `~/.workbuddy/app/app-config.json` | 仅读取 `personalization.customPrompt`：缺失或空字符串跳过；JSON 非法或值非字符串报错停止该项，禁止从其他字段推断 |
| MCP（GUID） | `~/.workbuddy/connectors/<uuid>/mcp.json` | UUID 目录名不区分大小写；读取顶层 `mcpServers` 对象 |
| MCP（默认） | `~/.workbuddy/connectors/default/mcp.json` | 所有 GUID 配置均未命中目标键时回退查找 |

跨 `skills/` 与 `connectors/skills/` 的技能目录名按**大小写不敏感**比较；若存在跨根重名，未通过 `--skill-root user|connector` 指定来源前拒绝打包重名项。

## 3. 输出包与共享 JSONL 规则

- **技能归档 `workbuddy-skills.zip`**：
  - 每个选中技能目录直接位于 ZIP 根（`<名称>/SKILL.md`），不得多套外层 `workbuddy/` 目录或写入绝对路径；
  - 排除 `.DS_Store`、`__MACOSX/`，拒绝符号链接；
  - 写入临时文件并通过 `testzip()` 与顶层 `<名称>/SKILL.md` 校验后原子替换。
- **结构化资产包 `workbuddy-import.jsonl`**：
  - UTF-8 **无 BOM**；
  - 每条记录为一个紧凑单行 JSON 对象（内嵌换行转义在 JSON 字符串内），每行以 LF（`\n`）结尾（含最后一行），禁止空行或 CR（`\r`）；
  - 每行必须包含非空字符串 `item_type`。

## 4. JSONL 记录结构

### 4.1 经验记忆（`memory_config.type = 2`）

```json
{"item_type":"memory","memory_config":{"unique_id":"<毫秒时间戳字符串>","type":2,"experience":{"name":"workbuddy","description":"","content":"<文件全文>"}}}
```

### 4.2 偏好记忆（`memory_config.type = 1`）

```json
{"item_type":"memory","memory_config":{"unique_id":"<毫秒时间戳字符串>","type":1,"preference":{"content":"<SOUL.md 全文>"}}}
```

### 4.3 自定义指令（`agents_md`，单例）

```json
{"item_type":"agents_md","agents_md_config":{"content":"<customPrompt 全文>"}}
```

### 4.4 连接器 MCP（`mcp`，整体集合，仅 streamable HTTP）

```json
{"item_type":"mcp","mcp_config":{"unique_id":"<name>","name":"<name>","transport_type":2,"streamable_http":{"url":"<url>"}}}
```

- **名称推导**：连接器技能目录 `connector-westock-mcp` → `mcpServers` 键 `connector:westock-mcp` → 导出 `name` 与 `unique_id` 为去掉前导 `connector:` 后的 `westock-mcp`（仅基于目录名，不读 `SKILL.md` 内部 `name`）。
- **解析优先级**：唯一命中 GUID `mcp.json` > `default/mcp.json`；若多个 GUID 同时包含同一键，报歧义错误停止；若均未命中，报错停止。
- **字段白名单与集合原子性**：只导出 `name` 与 `url`，严禁导出 `headers`、`token`、`command`、`args` 等字段。若任一选中服务缺少非空字符串 `url`（如 stdio 本地命令型），整个 MCP 集合报错并不写入半成品记录。

### 4.5 技能记录（仅豆包客户端云上传后写入）

```json
{"item_type":"skill","skill_config":{"unique_id":"<毫秒时间戳字符串>","zip_url":"<客户端云上传返回的真实非空 URL>"}}
```

本地导出阶段无客户端云上传能力，**不生成 `skill` 记录，严禁写入空 URL 或占位 URL**。

## 5. 分区冲突与原子写语义

- `agents_md`（及云上传后的 `skill`）为**单例**：包内最多 1 条（若原包已存在多条重复单例，判定原包损坏并拒绝写入）。
- `mcp` 为**整体集合**：所有 `item_type == "mcp"` 记录视为一个整体。
- `memory` 为**分区集合**：按 `memory_config.type` 划分为 `1`（偏好）和 `2`（经验）两个独立分区。
- **冲突处理**：目标单例/集合/分区已存在记录且未显式传入 `--overwrite` 时，报错退出（退出码 `3`），绝不静默追加；传入 `--overwrite` 时，仅在第一条匹配旧记录位置整体替换目标集合/分区，**其余 `item_type` 与另一记忆分区的原始行字节级原样保留**。
- **安全落盘**：同目录临时文件写入 → 重新解析全部物理行并核对非目标行零改动 → `os.replace` 原子替换。

## 6. 官方导入收尾要求

最终自动落库依赖豆包客户端内置能力：
1. **客户端「设置 → 数据管理 → 数据导入与同步」**原生通道；
2. **对话侧「AI资产导入豆包」插件**：须先预检该插件真实存在，由豆包客户端云上传 `workbuddy-skills.zip`（写入 `skill` 记录）与 `workbuddy-import.jsonl`（作为 `asset_url`），并由客户端上下文读取 `pc_uuid` 后按 `source_product=105`、`asset_types` 调用；
3. **手动兜底**：插件不可用时按 `guide` 指引手动导入技能 ZIP、复制记忆/指令并重新配置与授权 HTTP MCP。
