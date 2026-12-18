---
name: weekly-sales
description: 用审阅过的 CSV 生成中文销售周报，适用于周报汇总和订单核对。
version: '1.0.0'
---
# 销售周报

收到“生成销售周报”时，读取用户在当前会话指定的 CSV。所需字段为 order_id、status、amount。缺字段时列出字段并停止，不输出单数和金额。

按 [销售口径](references/口径.md) 计算，再按 @references/周报模板.md 交付。说明待核实订单。仅在当前会话返回结果，不发送消息。
