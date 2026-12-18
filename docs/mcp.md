# 本地 stdio MCP

本仓库提供可选的 MCP 子进程，启动命令是项目虚拟环境中的 `wb2doubao-mcp --config /path/to/config.json`。仅当宿主已明确支持本地 stdio、用户选择允许范围后才配置。豆包工作桌面对本地 stdio 的支持等待实机验证。

本机操作者先用 CLI 的 `inspect` 取得选中资产的 ID，再在仓库外准备一个 chmod 700 的控制目录和单独的 chmod 700 私有输出根。控制目录与来源、输出根各自独立。控制目录下的 config.json 应为 chmod 600，填入本机确认的绝对路径和资产 ID。

```json
{
  "version": 1,
  "out": "/path/to/private-output",
  "target": "销售测试身份",
  "sources": {
    "sales": {
      "path": "/path/to/approved-exchange",
      "asset_ids": ["从 inspect 复制所选资产 ID"]
    }
  }
}
```

stdio 工具按 `source_id`、`plan_id`、`run_id` 工作。先 `inspect_source`，用明确的 `asset_ids` 调用 `create_plan`。本人在真实终端运行 `./wb2doubao approve-mcp --config "$CONFIG" --plan-id "$PLAN_ID"`，核对预览后输入完整 ID。随后 `pack_approved` 方可生成本地包，`verify_run` 校验该运行。

协议批准记录放在控制目录内，模型工具没有创建权限。此边界针对 MCP 工具协议。若模型另行拥有操控终端或相同 OS 用户目录写权限，需要由宿主隔离这些能力。无配置时工具仍可诊断能力，读取与打包请求会被拒绝。
