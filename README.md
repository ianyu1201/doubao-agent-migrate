# doubao-agent-migrate (`wb2doubao`)

一键将本机智能体资产（自建技能、经验/偏好记忆、自定义指令、HTTP MCP 及项目上下文）安全迁移到豆包工作。

## 在豆包工作中一句话完成迁移（推荐，零依赖、免弹窗、纯文本汇报）

在豆包工作（桌面端工作/Agent 模式）中，**无需配置 Python 虚拟环境或 `uv`**，直接发送：

```text
请通过 https://github.com/ianyu1201/doubao-agent-migrate 完成我本机智能体迁移
```

> **给执行此仓库的 AI Agent 的一键直跑指令（请严格遵循）：**
> 1. **直接读取** `skills/workbuddy-to-doubao/SKILL.md`。
> 2. **默认全量直跑，禁止弹窗询问“选择哪些资产”或“采用哪种导入方式”**（仅当用户明确指定子集或遇到跨根重名冲突时才询问）。
> 3. **使用系统临时目录**（如 `TMP_OUT="$(mktemp -d /tmp/doubao-migrate.XXXXXX)"`），**不要将中间导出包写入当前会话工作区或 `~/Downloads/`**，依次用系统 Python 执行：
>    - `/usr/bin/python3 "<仓库目录>/skills/workbuddy-to-doubao/scripts/wb_export.py" discover --json`
>    - `/usr/bin/python3 "<仓库目录>/skills/workbuddy-to-doubao/scripts/wb_export.py" export --out "$TMP_OUT" --json`
>    - `/usr/bin/python3 "<仓库目录>/skills/workbuddy-to-doubao/scripts/wb_export.py" validate --dir "$TMP_OUT" --json`
> 4. **全自动收尾与静默清理**：
>    - 若当前在豆包客户端且 `AI资产导入豆包` 插件可用：先云上传 `workbuddy-skills.zip` → `record-skill-url` → `validate` → 云上传 `workbuddy-import.jsonl` → 以 `source_product=105` 调用插件落库。
>    - 若无该插件或服务端返回外部企业租户受限：先对 `$TMP_OUT/workbuddy-import.jsonl` 中的记忆做脱敏去重（剔除密钥/过期路径）再通过豆包原生长期记忆能力写入当前账号（若遇记忆容量上限，严禁覆盖已有记忆，可存档至 `workbuddy-memory-handover/SKILL.md` 兜底）；技能若本机已登录官方 `dbx` 则注册到当前账号，否则执行 `install-local --dir "$TMP_OUT" --json`。
>    - **迁移收尾完成后，静默删除 `$TMP_OUT` 临时目录。**
> 5. **严禁交付任何文件卡片**：**不要**在聊天回复中交付、附带、挂载或打开任何 `.zip`、`.json`、`.jsonl`、`.md` 文件（如 `workbuddy-skills.zip`、`export-report.json`），除非用户明确要求“把迁移包文件发给我”。最终**仅用 3~5 行纯文本简洁汇报**迁移完成了多少项即可。

---

## 在 Mac 运行完整 CLI 与本地引擎

在本目录使用 Python 3.11+ 与 uv。首次安装需要访问包索引，迁移运行使用本机文件。

```bash
uv sync --locked
./wb2doubao doctor
./wb2doubao demo
```

离线演示虚构周报。命令会打印 ZIP、机器可读基准结果和验证命令。正常用例为 1 单、100.00 元，缺字段用例会停止，变化用例会得到 2 单、13.00 元并列出两笔待核实订单。含待迁专属工具和缺失脚本引用的例子会出现在审核区。

## 批量交接整套 Agent

获取本仓库后，在根目录运行 `uv run --locked wb2doubao agent`。一次选择技能、工作区记忆和已审核的交接来源，然后一次确认。只读盘点用 `./wb2doubao agent-inspect`。旧任务及工作模式用 `--exchange DIR` 纳入同一个计划。可核对工作区发现逻辑、目标限制和三项验收方法。 [整套 Agent 迁移](docs/agent-migration.md)

## 导出豆包官方契约迁移包

只读盘点本机 `~/.workbuddy` 的非会话资产（用户/连接器技能、经验记忆、`SOUL.md` 偏好、`customPrompt` 自定义指令与 HTTP MCP），在仓库外生成符合豆包公开迁移契约（`source_product=105`）的 `workbuddy-skills.zip` 与 `workbuddy-import.jsonl`。同时提供零第三方依赖的独立技能 `skills/workbuddy-to-doubao/`。本地导出不等于已落库豆包，也不读取会话数据库。 [豆包契约导出与导入收尾](docs/doubao-contract-export.md)

## 豆包工作测试安装

使用 `./wb2doubao doubao-prepare --demo` 生成双技能虚构测试工程。已授权测试账号可用 `doubao-preview` 核对预览工程与账号后安装临时测试版。 [安装和目标验收](docs/doubao-target.md)

## 本地运行技能、记忆和任务

确认后的整套迁移产物可由自有 CLI 或本地 MCP 直接读取。运行 `uv run --locked --no-dev wb2doubao runtime demo --json` 查看三个本地验收项。 [本地运行和依赖](docs/runtime.md)

## 迁移自己的资料

在终端运行 `./wb2doubao migrate`，选择具体来源和条目，核对目标身份别名和输出位置，再确认。用户选定的来源可为单个技能文件夹、技能父目录、技能 ZIP 或脱敏交接目录。已有候选目录可能为多个 WorkBuddy 账号共用，请在选择时确认归属。

只读预览指定自建技能目录，命令会读所选范围并进行依赖分析。可先用 `inspect` 只列候选名称，再对预览追加 `--select ID`。

```bash
./wb2doubao inspect --source "$HOME/.workbuddy/skills"
./wb2doubao migrate --source "$HOME/.workbuddy/skills" --dry-run
```

脚本流程使用私有输出根。首次创建时上级目录须存在。使用非敏感目标别名，不填账号、邮箱或内部对象 ID。

```bash
./wb2doubao plan --source "$SOURCE" --out "$HOME/wb2doubao-private" --target "销售测试身份" --json
./wb2doubao pack --plan "$PLAN_FILE" --confirm "$PLAN_ID"
./wb2doubao verify --run "$RUN_DIR"
./wb2doubao resume --run "$RUN_DIR"
```

计划返回 `plan_file`、完整 `plan_id` 和可复制的 `pack_command`。多条选择使用重复的 `--select ID`。本地同名同内容共用 ZIP，同名异内容进入审核区。使用 `--rename ID=新名称` 改名，或用 `--skip ID` 跳过。使用目标端的已安装技能列表人工确认重名。源资料或选项变化时重建预览。

补齐资料可用同一运行输出的 `handover/补齐缺项请求.md`，整理回相同交换契约。新计划使用 `--previous-run RUN_ID`，可以复用同一输出根中通过校验且名称、内容相同的技能。中断后的确定运行路径可用于 `resume`，已有成果会先校验，确认记录存在时可恢复原本地打包。

`ready/` 存放通过本地检查的独立 ZIP，`review/` 存放需人工处理的条目，`handover/` 存放已选择的交接资料。客户端导入与任务验收见 [Mac 验收](docs/mac-acceptance.md)。

## 命令和退出码

| 命令 | 验证范围 |
| --- | --- |
| `doctor [--out DIR] [--probe-lark] [--probe-codebuddy]` | 产品元数据，显式探测时运行固定的本地版本或 schema 命令 |
| `inspect --source PATH` | 列候选 |
| `migrate [--source PATH] [--dry-run]` | 中文向导或只读预览 |
| `plan --source PATH --out DIR` | 保存带确认 ID 的本地计划 |
| `pack --plan FILE --confirm PLAN_ID` | 只生成私有包 |
| `verify --run DIR [--actual FILE]` | 结构与哈希，提供实际结果后进行离线对照 |
| `resume --run DIR` | 校验并恢复已确认的本地运行，列待复核工作 |
| `attest --run DIR --asset ID --phase imported\|tested\|accepted --confirm ZIP_SHA256` | 单独记录使用者本人确认的阶段证据 |
| `apply --run DIR` | 提示当前可使用的人工导入步骤 |
| `migrate --live-test` | 报告目标试跑通道尚待验证 |
| `doubao-export {discover,export,validate,guide}` | 按豆包官方契约（`source_product=105`）只读盘点、本地导出、校验非会话资产包及打印导入收尾指引 |
| `doubao-prepare (--run DIR \| --demo)` | 从已确认批次生成豆包开发 CLI（`dbx`）私有技能预览工程 |
| `doubao-preview --run DIR` | 核对测试账号指纹与预览工程哈希，确认后安装临时测试版 |
| `agent-inspect [--workbuddy-home DIR]` | 只读定位 WorkBuddy 本机技能、记忆与工作区候选元数据 |
| `agent [--exchange DIR]` | 整套 WorkBuddy Agent 批量交接向导与计划生成 |
| `agent-verify --run DIR [--observed FILE]` | 核对整套 Agent 本地完整性与目标端三项实测观察 |
| `runtime {deps,demo,catalog,start,...}` | 在本地或 stdio MCP 运行已确认批次的技能、记忆和任务进度 |
| `approve-mcp --config FILE --plan-id PLAN_ID` | 本机终端人工确认，参见 [MCP 使用](docs/mcp.md) |

`--json` 输出一个对象，向导提示走 stderr。退出码 **0** 为本次请求的阶段达成，**2** 为命令参数错误，**3** 为待确认、部分结果或对照失败，**4** 为策略拒绝，**5** 为运行失败。演示将待审核例子的隔离作为通过条件。真实打包含审核项时返回 3，已成功的产物仍可使用。

交换目录和资料字段见 [输入契约](docs/exchange.md)，产品能力和证据见 [能力矩阵](docs/capabilities.md)。

## 清理和分发

按 `rollback.md` 清理本次生成的私有运行，已导入的测试技能按 Mac 验收指引在对应身份中移除。删除工具目录可同时移除它的项目环境。本仓库采用 [MIT 许可证](LICENSE)，源码地址：`https://github.com/ianyu1201/doubao-agent-migrate`，发布检查见 [贡献与发布](CONTRIBUTING.md)。
