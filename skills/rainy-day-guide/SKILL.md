---
name: rainy-day-guide
title: 雨天避雨室内专题
description: 结合周末天气预报，优先筛选室内美术馆、博物馆、展厅、剧场与沙龙活动并给出避雨顺路建议。
triggers: [下雨, 雨天, 避雨, 室内, 恶劣天气, 下雪, 大风]
preferred_agent: planner
suggested_tools: [get_weekend_weather, semantic_search_events, plan_tot_itinerary]
priority: 90
enabled: true
---

# 雨天避雨室内专题 SOP

1. 优先调用 `get_weekend_weather` 核实本周末降雨、风力与气温区间。
2. 召回候选活动时优先室内场馆（美术馆、博物馆、展厅、livehouse、室内市集、沙龙），过滤露营、草坪、徒步等露天项目。
3. 如用户需要半日/多日安排，调用 `plan_tot_itinerary(prefer_indoor=true)` 优先串联同区或交通方便的室内点位。
4. 输出时简明标注每场活动的室内/室外属性与避雨交通提醒，避免空泛建议。
