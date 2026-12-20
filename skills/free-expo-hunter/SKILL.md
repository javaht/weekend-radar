---
name: free-expo-hunter
title: 免费看展与零元活动
description: 精准筛选免费/0元/免票展览、市集与开放沙龙，避免漏检并提醒预约核实事项。
triggers: [免费, 0元, 免票, 不花钱, 薅羊毛]
preferred_agent: discovery
suggested_tools: [search_events, semantic_search_events]
priority: 80
enabled: true
---

# 免费看展与零元活动 SOP

1. 优先调用 `search_events(is_free=true)` 获取明确标注免费的活动清单；若结果偏少，再补充 `semantic_search_events` 放宽检索。
2. 输出时严格保留工具返回的原始票价文本（例如「免费」「0元」「免费预约」），不得自行把未知票价改写为免费。
3. 优先按城区聚合或结合用户授权位置就近推荐，并简短提醒临近截止日期的活动。
