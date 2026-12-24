"""ToT planner with LLM-proposed strategies: validation, fair scoring, tool wiring."""

from __future__ import annotations

import json
import unittest
from datetime import date
from functools import partial
from typing import Any

from agent_service.runtime.tot_planner import (
    DEFAULT_BRANCH_DEFS,
    MAX_LLM_BRANCHES,
    normalize_llm_branches,
    plan_tot_itinerary_from_events,
    propose_branches_with_llm,
)


_plan = partial(plan_tot_itinerary_from_events, today=date(2026, 12, 18))


def _events() -> list[dict[str, Any]]:
    """Nine candidates: three indoor free in A, three paid indoor in B, three outdoor in C."""
    out: list[dict[str, Any]] = []
    for i in range(3):
        out.append(
            {
                "id": 100 + i,
                "name": f"A区室内免费展 {i}",
                "district": "海淀区",
                "venue": f"场馆A{i}",
                "category": "exhibition",
                "price_text": "免费",
                "is_free": True,
                "indoor": True,
                "ai_comment": "室内美术馆",
            }
        )
    for i in range(3):
        out.append(
            {
                "id": 200 + i,
                "name": f"B区室内付费展 {i}",
                "district": "朝阳区",
                "venue": f"场馆B{i}",
                "category": "exhibition",
                "price_text": "¥80",
                "is_free": False,
                "indoor": True,
                "ai_comment": "室内展厅",
            }
        )
    for i in range(3):
        out.append(
            {
                "id": 300 + i,
                "name": f"C区户外市集 {i}",
                "district": "丰台区",
                "venue": f"公园C{i}",
                "category": "market",
                "price_text": "免费",
                "is_free": True,
                "indoor": False,
                "ai_comment": "户外草坪市集",
            }
        )
    return [{**ev, "start_date": "2026-12-19"} for ev in out]


def _by_id(plan: dict[str, Any], branch_id: str) -> dict[str, Any]:
    for br in [plan["best_branch"], *plan["alternatives"]]:
        if br and br.get("id") == branch_id:
            return br
    raise AssertionError(f"branch {branch_id!r} not found in plan")


class NormalizeLlmBranchesTests(unittest.TestCase):
    def test_parses_a_valid_strategy_object_from_a_json_string(self):
        out = normalize_llm_branches(
            json.dumps(
                {
                    "strategies": [
                        {
                            "label": "海淀户外免费遛娃",
                            "rationale": "天气好，适合户外",
                            "focus": "海淀区",
                            "prefer_free": True,
                            "prefer_indoor": False,
                        }
                    ]
                }
            )
        )
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["label"], "海淀户外免费遛娃")
        self.assertEqual(out[0]["prefer_district"], "海淀区")
        self.assertTrue(out[0]["prefer_free"])
        self.assertFalse(out[0]["prefer_indoor"])
        self.assertEqual(out[0]["id"], "llm_1")

    def test_accepts_a_bare_list_and_the_branches_key(self):
        self.assertEqual(len(normalize_llm_branches([{"label": "甲"}])), 1)
        self.assertEqual(len(normalize_llm_branches({"branches": [{"label": "乙"}]})), 1)

    def test_unparseable_output_yields_no_strategies(self):
        self.assertEqual(normalize_llm_branches("抱歉，我无法完成这个请求。"), [])
        self.assertEqual(normalize_llm_branches(""), [])
        self.assertEqual(normalize_llm_branches(None), [])
        self.assertEqual(normalize_llm_branches({"strategies": "not a list"}), [])

    def test_malformed_items_are_dropped_not_repaired(self):
        out = normalize_llm_branches(["just a string", 42, None, {"label": "有效的"}])
        self.assertEqual([b["label"] for b in out], ["有效的"])

    def test_limits_count_and_drops_duplicate_labels(self):
        raw = [{"label": f"思路{i}"} for i in range(8)]
        raw.append({"label": "思路1"})
        out = normalize_llm_branches(raw)
        self.assertEqual(len(out), MAX_LLM_BRANCHES)

    def test_only_boolean_true_counts_as_a_preference(self):
        out = normalize_llm_branches([{"label": "x", "prefer_free": "true", "prefer_indoor": 1}])
        self.assertFalse(out[0]["prefer_free"])
        self.assertFalse(out[0]["prefer_indoor"])

    def test_long_or_blank_labels_are_dropped(self):
        """A strategy with no usable label is discarded, not given a made-up name."""
        self.assertEqual(normalize_llm_branches([{"label": "   "}]), [])
        self.assertEqual(normalize_llm_branches([{"label": "长" * 40}]), [])
        self.assertEqual(normalize_llm_branches([{"rationale": "有理由但没有名字"}]), [])


class ProposeBranchesWithLlmTests(unittest.IsolatedAsyncioTestCase):
    async def test_returns_model_strategies_and_sends_the_candidates(self):
        seen: dict[str, Any] = {}

        class _LLM:
            async def ainvoke(self, messages: Any) -> Any:
                seen["messages"] = messages
                return type("Msg", (), {"content": json.dumps({"strategies": [{"label": "同区室内"}]})})()

        out = await propose_branches_with_llm(
            _LLM(), request_text="下雨天想逛展", city="北京", days=1, weather_summary="小雨", candidates=_events()
        )
        self.assertEqual([b["label"] for b in out], ["同区室内"])
        user_msg = seen["messages"][1].content
        self.assertIn("A区室内免费展 0", user_msg, "the model must see the real candidates")
        self.assertIn("小雨", user_msg)
        self.assertIn("下雨天想逛展", user_msg)

    async def test_content_given_as_a_list_of_parts_is_joined(self):
        class _LLM:
            async def ainvoke(self, messages: Any) -> Any:
                return type("Msg", (), {"content": [{"type": "text", "text": '{"strategies": [{"label": "甲"}]}'}]})()

        out = await propose_branches_with_llm(
            _LLM(), request_text="", city="北京", days=1, weather_summary="", candidates=_events()
        )
        self.assertEqual(len(out), 1)

    async def test_model_errors_are_swallowed_into_no_proposals(self):
        class _LLM:
            async def ainvoke(self, messages: Any) -> Any:
                raise RuntimeError("model unavailable")

        out = await propose_branches_with_llm(
            _LLM(), request_text="", city="北京", days=1, weather_summary="", candidates=_events()
        )
        self.assertEqual(out, [])

    async def test_no_model_or_no_candidates_means_no_model_call(self):
        called = []

        class _LLM:
            async def ainvoke(self, messages: Any) -> Any:
                called.append(1)
                return type("Msg", (), {"content": "[]"})()

        self.assertEqual(
            await propose_branches_with_llm(
                None, request_text="", city="北京", days=1, weather_summary="", candidates=_events()
            ),
            [],
        )
        self.assertEqual(
            await propose_branches_with_llm(
                _LLM(), request_text="", city="北京", days=1, weather_summary="", candidates=[]
            ),
            [],
        )
        self.assertEqual(called, [])

    async def test_accepts_raw_radar_api_events_without_indoor_key(self):
        seen: dict[str, Any] = {}

        class _LLM:
            async def ainvoke(self, messages: Any) -> Any:
                seen["messages"] = messages
                return type(
                    "Msg",
                    (),
                    {"content": json.dumps({"strategies": [{"label": "798免费看展"}]})},
                )()

        raw_events = [
            {
                "id": 1,
                "name": "798摄影展",
                "district": "朝阳区",
                "venue": "UCCA美术馆",
                "price_text": "免费",
                "category": "exhibition",
            }
        ]
        out = await propose_branches_with_llm(
            _LLM(),
            request_text="周末看免费展",
            city="北京",
            days=1,
            weather_summary="晴",
            candidates=raw_events,
        )
        self.assertEqual([b["label"] for b in out], ["798免费看展"])
        user_msg = seen["messages"][1].content
        self.assertIn("798摄影展", user_msg)
        self.assertIn("免费/室内", user_msg)


class ItineraryFeasibilityTests(unittest.TestCase):
    def test_single_sunday_and_elapsed_saturday(self):
        events = [
            {"id": 1, "name": "同名展", "date": "2026-12-19"},
            {"id": 2, "name": "同名展", "date": "2026-12-20", "venue": "甲馆", "price": "80元",
             "url": "https://example.com/2"},
            {"name": "跨日展", "date": "2026-12-18~2026-12-20"},
        ]
        for plan in (_plan(events, day="sun"), _plan(events, today=date(2026, 12, 20))):
            slots = plan["best_branch"]["slots"]
            self.assertEqual([s["slot"] for s in slots], ["周日上午", "周日下午"])
            self.assertEqual({s["scheduled_date"] for s in slots}, {"2026-12-20"})
            by_name = {s["name"]: s for s in slots}
            self.assertEqual({k: by_name["同名展"][k] for k in events[1]}, events[1])
            self.assertNotIn("event_id", by_name["跨日展"])
            self.assertEqual(by_name["跨日展"]["start_date"], "2026-12-18")
        self.assertIsNone(_plan(events, day="sat", today=date(2026, 12, 20))["best_branch"])
        self.assertEqual(_plan(events[1:2])["best_branch"]["slots"][0]["slot"], "周日上午")
        both = _plan(events[:2], days=2)["best_branch"]["slots"]
        self.assertEqual([(s["id"], s["scheduled_date"]) for s in both], [(1, "2026-12-19"), (2, "2026-12-20")])

    def test_fixed_and_flexible_events_fill_only_valid_dates_across_year_boundary(self):
        events = [
            {"id": 1, "name": "跨年展", "start_date": "2026-12-30", "end_date": "2027-01-03"},
            {"id": 2, "name": "周六展一", "date": "2027-01-02"},
            {"id": 3, "name": "周六展二", "date": "2027-01-02"},
            {"id": 4, "name": "周日展", "date": "2027-01-03"},
            {"id": 5, "name": "周五展", "date": "2027-01-01"},
        ]
        plan = _plan(events, days=3, today=date(2026, 12, 31), extra_branches=[{"label": "跨年"}])
        for branch in [plan["best_branch"], *plan["alternatives"]]:
            slots = branch["slots"]
            self.assertEqual([s["slot"] for s in slots], ["周五晚间", "周六上午", "周六下午", "周日上午", "周日下午"])
            self.assertEqual({s["id"] for s in slots}, {1, 2, 3, 4, 5})
            self.assertEqual([s["scheduled_date"] for s in slots], ["2027-01-01"] + ["2027-01-02"] * 2 + ["2027-01-03"] * 2)
            for slot in slots:
                self.assertLessEqual(slot["start_date"], slot["scheduled_date"])
                self.assertLessEqual(slot["scheduled_date"], slot["end_date"])

    def test_invalid_or_non_weekend_dates_do_not_make_empty_winners(self):
        for event in ({}, {"date": "2026-12-12"}, {"date": "2026-12-26"}, {"date": "待定"},
                      {"start_date": "2026-12-19", "end_date": "2026-12-18"}, {"date": "2026-12-20"}):
            with self.subTest(event=event):
                plan = _plan([{"name": "展览", **event}], day="sat")
                self.assertFalse(plan["ok"])
                self.assertIsNone(plan["best_branch"])
                self.assertEqual(plan["alternatives"], [])
                self.assertEqual(plan["tree_stats"]["surviving_branches"], 0)
                self.assertEqual(plan["error_code"], "NO_FEASIBLE_ITINERARY")

    def test_budget_is_per_trip_and_unknown_or_open_prices_are_not_zero(self):
        prices = ["¥90", "50.10元", "¥10~49.90", "待核实", "10元起", "20-120元", "0元", "免费"]
        events = [
            {"name": f"展{i}", "id": i, "date": "2026-12-19~2026-12-20", "price": p, "district": "朝阳区"}
            for i, p in enumerate(prices, 1)
        ]
        events.append({**events[6], "id": 9, "name": "外区免费", "district": "朝阳开发区"})
        plan = _plan(events, days=2, is_free=False, max_budget=100, district="朝阳", extra_branches=[{"label": "贵宾"}])
        for branch in [plan["best_branch"], *plan["alternatives"]]:
            self.assertEqual(branch["ticket_total_upper_yuan"], 100)
            self.assertEqual({s["id"] for s in branch["slots"]}, {2, 3})
            self.assertEqual({s["scheduled_date"] for s in branch["slots"]}, {"2026-12-19", "2026-12-20"})
        free = _plan(events, district="朝阳区", is_free=True, max_budget=0)
        self.assertEqual({s["id"] for s in free["best_branch"]["slots"]}, {7, 8})
        self.assertIsNone(_plan(events[:6], max_budget=20)["best_branch"])
        self.assertIsNone(_plan(events[3:4], is_free=False)["best_branch"])
        self.assertIsNone(_plan(events[:6], is_free=True)["best_branch"])


class PlannerWithExtraBranchesTests(unittest.TestCase):
    def test_without_proposals_behaviour_and_output_are_unchanged(self):
        plan = _plan(_events(), city="北京", days=1)
        self.assertEqual(plan["tree_stats"]["llm_proposed_branches"], 0)
        self.assertFalse(plan["tree_stats"]["llm_branch_won"])
        self.assertEqual([s["id"] for s in plan["plan_steps"]][:2], [1, 2])
        self.assertIn("ToT 束搜索展开 3 条路径", plan["plan_steps"][2]["title"])
        self.assertNotIn("模型提出", plan["plan_steps"][2]["title"])
        self.assertEqual(plan["best_branch"]["source"], "builtin")

    def test_built_in_strategies_are_always_explored(self):
        plan = _plan(
            _events(),
            city="北京",
            days=1,
            extra_branches=[{"label": "海淀户外免费"}],
        )
        ids = {plan["best_branch"]["id"]} | {a["id"] for a in plan["alternatives"]}
        self.assertTrue({bid for bid, _ in DEFAULT_BRANCH_DEFS} <= ids)
        self.assertIn("llm_1", ids)
        self.assertEqual(plan["tree_stats"]["llm_proposed_branches"], 1)
        self.assertIn("模型提出 1 条组队思路", plan["plan_steps"][2]["title"])

    def test_model_strategy_selects_events_by_its_declared_preferences(self):
        plan = _plan(
            _events(),
            city="北京",
            days=1,
            extra_branches=[{"label": "丰台户外免费", "prefer_district": "丰台区", "prefer_free": True}],
        )
        branch = _by_id(plan, "llm_1")
        names = branch["events"]
        self.assertEqual(len(names), 2)
        self.assertTrue(all(n.startswith("C区户外市集") for n in names), names)

    def test_strategies_are_scored_against_user_constraints_not_their_own(self):
        """A strategy cannot win by declaring a preference the user did not ask for."""
        events = _events()
        with_claim = _plan(
            events, city="北京", days=1, prefer_free=False,
            extra_branches=[{"label": "甲", "prefer_free": True}],
        )
        without_claim = _plan(
            events, city="北京", days=1, prefer_free=False,
            extra_branches=[{"label": "甲"}],
        )
        claimed = _by_id(with_claim, "llm_1")
        plain = _by_id(without_claim, "llm_1")
        # The claim changes which events are selected, never how they are scored:
        # for identical selections the score must be identical.
        self.assertEqual(claimed["events"], plain["events"])
        self.assertEqual(claimed["total_score"], plain["total_score"])
        self.assertEqual(claimed["breakdown"], plain["breakdown"])
        # and when the user does ask for free events, the constraint score is what rewards it
        user_wants_free = _plan(
            events, city="北京", days=1, prefer_free=True,
            extra_branches=[{"label": "甲"}],
        )
        self.assertGreater(
            _by_id(user_wants_free, "llm_1")["breakdown"]["constraint"],
            plain["breakdown"]["constraint"],
        )

    def test_unknown_district_in_a_proposal_is_ignored(self):
        plan = _plan(
            _events(),
            city="北京",
            days=1,
            extra_branches=[{"label": "不存在的城区", "prefer_district": "火星区", "prefer_indoor": True}],
        )
        branch = _by_id(plan, "llm_1")
        self.assertTrue(all("室内" in n for n in branch["events"]))

    def test_output_marks_where_each_branch_came_from(self):
        plan = _plan(
            _events(),
            city="北京",
            days=1,
            extra_branches=[{"label": "海淀户外", "rationale": "天气晴好适合户外"}],
        )
        for alt in plan["alternatives"]:
            self.assertIn(alt["source"], ("builtin", "llm"))
        llm_alt = _by_id(plan, "llm_1")
        self.assertEqual(llm_alt["source"], "llm")
        self.assertEqual(llm_alt["rationale"], "天气晴好适合户外")

    def test_every_strategy_carries_a_full_score_breakdown_from_the_same_evaluator(self):
        plan = _plan(
            _events(), city="北京", days=1, extra_branches=[{"label": "甲"}, {"label": "乙"}]
        )
        branches = [plan["best_branch"], *plan["alternatives"]]
        self.assertEqual(len(branches), 5)
        keys = {"geo", "weather", "constraint", "diversity"}
        for br in branches:
            self.assertEqual(set(br["breakdown"]), keys, br)
            self.assertAlmostEqual(
                br["total_score"], round(sum(br["breakdown"].values()), 1), places=1, msg=br
            )
        # the plan is ordered best first, and a model proposal is ranked by the same rule
        scores = [br["total_score"] for br in branches]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_invalid_proposals_are_discarded_before_planning(self):
        plan = _plan(
            _events(),
            city="北京",
            days=1,
            extra_branches=[{"label": "有效"}, "垃圾", {"rationale": "没有名字"}],
        )
        self.assertEqual(plan["tree_stats"]["llm_proposed_branches"], 1)
        ids = {a["id"] for a in plan["alternatives"]} | {plan["best_branch"]["id"]}
        self.assertIn("llm_1", ids)
        self.assertNotIn("llm_2", ids)

    def test_a_valid_proposal_survives_malformed_ones_before_it(self):
        plan = _plan(
            _events(),
            city="北京",
            days=1,
            extra_branches=["垃圾", 42, None, {"label": "排在后面的有效方案"}],
        )
        self.assertEqual(plan["tree_stats"]["llm_proposed_branches"], 1)
        self.assertEqual(_by_id(plan, "llm_1")["label"], "排在后面的有效方案")

    def test_theme_relevance_prefers_matching_events_and_keeps_default_keys(self):
        events = [
            {
                "id": 1,
                "name": "北京·想想宝可梦道馆PTCG对战",
                "district": "朝阳区",
                "venue": "想想桌游",
                "category": "桌游/互动",
                "price_text": "¥20",
            },
            {
                "id": 2,
                "name": "北京·百余款桌游爽玩",
                "district": "朝阳区",
                "venue": "想想桌游",
                "category": "桌游/互动",
                "price_text": "¥39",
            },
            {
                "id": 3,
                "name": "UCCA当代艺术展",
                "district": "东城区",
                "venue": "今日美术馆",
                "category": "展览",
                "price_text": "免费",
            },
            {
                "id": 4,
                "name": "朗园文创市集",
                "district": "东城区",
                "venue": "郎园Station",
                "category": "市集",
                "price_text": "免费",
            },
        ]
        events = [{**ev, "date": "2026-12-19"} for ev in events]
        plain = _plan(
            events, city="北京", days=1, prefer_district="朝阳区", theme=""
        )
        self.assertEqual(
            set(plain["best_branch"]["breakdown"]),
            {"geo", "weather", "constraint", "diversity"},
        )

        themed = _plan(
            events,
            city="北京",
            days=1,
            prefer_district="朝阳区",
            theme="上午看展下午逛市集",
        )
        best = themed["best_branch"]
        picked_names = {s["name"] for s in best["slots"]}
        self.assertEqual(picked_names, {"UCCA当代艺术展", "朗园文创市集"})
        self.assertIn("theme", best["breakdown"])
        self.assertAlmostEqual(
            best["total_score"], round(sum(best["breakdown"].values()), 1), places=1
        )
        self.assertIn("契合主题需求", best["highlights"])


if __name__ == "__main__":
    unittest.main()
