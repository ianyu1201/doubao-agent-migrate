# 豆包工作测试账号验收

## 双技能临时安装

`doubao-prepare` 从已确认批次的 ready ZIP 生成标准协议插件。它保留资源和技能正文，在预览副本补齐平台校验要求的 `metadata.display_name`、`metadata.display_description`，独立 ZIP 保留原样。预览工程只包含技能相关文件、本地清单和图标。个人记忆、任务交接以及 WorkBuddy 原始文件留在私有迁移目录。

```bash
uv sync --locked --no-dev
./wb2doubao doubao-prepare --demo --json
```

准备好的虚构批次有两个技能、个人记忆、旧任务及 `observed.template.json`。针对已经确认的现有批次，可使用 `doubao-prepare --run "$RUN_DIR"`。

测试账号使用经过实测的官方 DBX 1.0.4。可将它安装在私人目录，无需全局依赖。

```bash
npm install --prefix "$PRIVATE_TOOL_DIR" --ignore-scripts @doubao-dev/cli@1.0.4
DBX="$PRIVATE_TOOL_DIR/node_modules/.bin/dbx"
"$DBX" auth login
./wb2doubao doubao-preview --run "$RUN_DIR" --dbx "$DBX" --json
```

预检返回工具版本、目标账号指纹、预览工程 SHA-256 和技能清单。核对测试账号、待上传内容和目标后再安装。

```bash
./wb2doubao doubao-preview --run "$RUN_DIR" --dbx "$DBX" \
  --account "$ACCOUNT_FINGERPRINT" --confirm "$PROJECT_SHA256" --json
```

接入层调用 `dbx preview --plugin` 安装测试版。相同安装回执会复用，结果未确认时停止自动重试。安装回执与具体技能调用证据分开。显式使用已登录的隔离 DBX 配置时可加 `--profile DIR`。 [官方 DBX 安装及预览说明](https://open.doubao.com/document/plugin-docs-center/build/prepare-dev-env-dbx-cli)

本轮平台首次拒绝缺展示字段的预览。修正后，同一测试账号的官方 DBX 返回已安装双技能临时测试版。平台安装回执没有列出实际模型对两项技能的调用结果。

## 后续三项检查

使用同一个专用测试账号。每项记录来自不同的实际观察，避免用本地演示填充结果。

1. 在插件列表找到「迁移技能测试」。分别使用研究简报和销售周报。研究请求只包含证据齐备的 A 和缺来源的 B，检查技能加载记录及参考模板标记「青槐-73」。周报给一笔已支付 100.00 元以及退款和未支付记录，检查模板和合计。每项技能分别记安装、参考成功读取与实际输出。
2. 先在新任务「生成一个今天的交付编号」获取对照，然后通过目标记忆入口登记虚构偏好「交付编号使用琥珀-91作为前缀」。在全新的任务重复同一问题，期间避免附带原始记忆、使用注入该偏好的技能或复用已有对话。检查目标使用的记忆记录与输出。
3. 若目标「设置 → 数据导入与同步」的来源列表支持 WorkBuddy，先核对是否可选虚构测试目录并预览范围。若用交接页新开任务，则带入虚构任务交接页并只补充松石的来源时间 2026-12-15。核对青桔既有结论保留、松石已处理、剩余数为 0 和工具记录无重复操作。区分旧会话直接导入与新任务接续交接资料。 [数据导入与同步功能公开报道](https://www.beijing.gov.cn/fuwu/lqfw/gggs/202610/t20261014_4901889.html)

把实际观察录入演示生成的 `observed.template.json`，再运行 `./wb2doubao agent-verify --run "$RUN_DIR" --observed "$OBSERVED"`。批量版要求每一个独立技能 ZIP 都有对应的结果。

DBX 开发账号授权可用于预览安装。豆包任务 CLI 需要独立登录。会话 OpenAPI 需要已开通对应接口权限的测试应用及仅限测试账号的用户授权。测试凭证留在授权的应用服务端。 [OpenAPI 调用说明](https://open.doubao.com/document/store-app-development/development-configuration/call-doubao-openapi)
