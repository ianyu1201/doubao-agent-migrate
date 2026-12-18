# 交换目录 v1

这是 wb2doubao 的公开输入契约。由资料所有者选择并审阅源文件，未知格式会进入审核流程。JSON 严格匹配对应 schema，越权字段和未知版本会给出原因码，连接器的未知 JSON 只保留固定诊断。

| 路径 | 内容 |
| --- | --- |
| `skills/<自建技能>/SKILL.md` | 安全 YAML frontmatter，至少含 `name`、`description` 和正文。名称使用小写拉丁字母、数字和连字符，版本可放在 `metadata.version` |
| `memory.md` | 二级标题为「个人偏好」「项目规则」「共享规则」。各条用三级标题，以及「规则」「来源」「范围」「更新时间」「冲突」五个原文条目。范围须与二级标题一致 |
| `projects/*.md` | 二级标题「目标」「最新决策」「产物」「进度」「已执行及不得重做」「下一步」「来源」 |
| `modes/*.md` | 二级标题「模式」「工作方式」「工具与权限」「人工确认」「适用范围」 |
| `tasks/*.md` | 二级标题「目标」「进度」「已执行及不得重做」「下一步」「产物」「来源」 |
| `roles/*.md` | 二级标题「职责」「工具」「禁做事项」「人工确认」「适用范围」。范围填「个人」或「团队」 |
| `connectors.json` | `schemas/connectors.schema.json`。逐动作指定 read、write、send，提供输入、输出、范围、源端授权及替代方式 |
| `schedules.json` | `schemas/schedules.schema.json`。输出草案的 enabled 固定为 false |
| `marketplace.json` | `schemas/marketplace.schema.json`。只记录允许公开的名称、功能与重装渠道 |
| `samples/` | 客户确认的虚构或脱敏文本样例。`expected.json` 使用 `schemas/checks.schema.json`，当前结构适合周报类计数、金额、异常和缺字段对照 |

带相对引用的资源保存在技能范围内，例如 `@references/口径.md`、`[模板](references/模板%20样式.md)`。工具会递归核对技能资源内的相对引用。技能入口位于 ZIP 根，示例把输入顶层的版本字段标准化为 `metadata.version`，并保留正文与模板变量。原始输入按已选择的范围做 SHA-256 快照。

正例见 [虚构周报目录](../examples/weekly-sales/)，反例见 [未知格式与越权字段](../examples/invalid/)。交接文档中保留的用户文字使用惰性 Markdown 文本块显示。

受审阅的个人记忆条目可加一行「- 交付编号前缀：琥珀-91」。本地运行要求前缀在已批准条目间一致，且对应条目明确记录「冲突：无」。
