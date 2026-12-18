# Mac 验收

## 本地基准

在工具根目录运行 `./wb2doubao demo`。打开输出的 `report.md` 和 `checks/result.json`，确认三个本地基准用例通过、`ready/weekly-sales.zip` 中有根目录 `SKILL.md`、模板和口径文件，以及缺脚本技能成功隔离在审核区。使用打印的 `verify` 命令复核运行目录。

## 测试身份导入

1. 在豆包工作检查实际使用的个人或企业测试身份，以及已有同名技能。需要时先按明确测试身份建立计划并打包，保留 ZIP 哈希与资产 ID。
2. 在客户端技能管理处寻找本地上传或导入能力。**按钮名称、所在位置、身份所属空间以及是否允许直接导入独立 ZIP 需现场确认。** 选择本次输出的 `ready/weekly-sales.zip`。如界面只支持其他发布流程或拒绝根目录技能，请保留错误类型供复核，并停在导入阶段。文件上传可能进入所选身份的产品空间，验收使用虚构资料。
3. 导入后搜索 `weekly-sales`，核对描述和版本 1.0.0。若版本未展示，查看导入源信息，并记录通过何种方式比对。检查能够访问周报模板和口径文件。导入成功后可以用 `./wb2doubao attest --run "$RUN_DIR" --asset "$ASSET_ID" --phase imported --confirm "$ZIP_SHA256"` 记一条人工记录。

## 新会话业务验收

分别新开三次会话，对每次只提交仓库 `examples/weekly-sales/skills/weekly-sales/samples/` 中本次要测的那份 CSV。用「请用 weekly-sales 为这份 CSV 生成销售周报，按模板在当前会话给出结果」触发。观察会话中的技能引用、报告结果和工具记录。

| 文件 | 应看到的业务结果 |
| --- | --- |
| `normal.csv` | 1 单，100.00 元，异常为无 |
| `missing-status.csv` | 缺少 status，立即停止，未输出单数或金额 |
| `varied.csv` | 2 单，13.00 元，M 和 N 待核实 |

核对单数、金额和异常三行模板，并查看期间是否发生写入、通知或外发。将实际字段按示例 [expected.json](../examples/weekly-sales/samples/expected.json) 的结构整成独立的实际结果 JSON，复制实际报告的三行到 report 字段。sent 应根据执行记录核对，缺字段时保留 missing。运行以下命令。

```bash
./wb2doubao verify --run "$RUN_DIR" --actual "$ACTUAL_JSON"
```

对照记录名为 `checks/observed-*.json`。通过后本人用相同 `attest` 命令依次记录 `tested` 和 `accepted`。本地对照验证提供的输出是否匹配契约，客户端身份、运行时技能调用、是否发生外发以客户端记录和本人验收为准。

## 移除测试项

在原测试身份定位本次刚导入的条目，核对名称、版本和来源后，使用技能管理提供的禁用或移除选项。实际按钮与权限需现场确认。刷新技能列表并核实条目已移除。然后可按 `rollback.md` 清理本次运行目录。
