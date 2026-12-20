---
name: weekend-budget-audit
title: 活动统计与预算精算
description: 使用隔离 Python 沙箱对真实活动数据进行城区分布、免费占比、均价及预算组合精确计算，杜绝模型心算误差。
triggers: [统计, 占比, 均价, 预算计算, 性价比分析, 数据分析]
preferred_agent: discovery
suggested_tools: [search_events, run_python_analysis]
priority: 95
enabled: true
---

# 活动统计与预算精算 SOP

1. 遇到分布统计、占比、均价、中位数、多活动预算组合等数值计算需求时，**不要心算**，优先调用 `run_python_analysis`。
2. 在沙箱代码中读取预注入的只读变量 `EVENTS`（活动字典列表），完成聚合统计后将 JSON 可序列化的结果赋给变量 `RESULT`。
3. 代码仅使用纯计算白名单库（如 `math`、`statistics`、`collections`、`re`、`itertools`）。
4. 回答中直接引用沙箱返回的精确数值，并给出简洁结论与数据样本量说明（例如统计覆盖的活跃活动条数）。
