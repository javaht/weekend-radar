"""TokenBudget usage accounting, including provider prompt-cache hits."""

from __future__ import annotations

import unittest
from typing import Any

from agent_service.runtime.loop_controls import TokenBudget


def _msg(
    *,
    usage_metadata: dict[str, Any] | None = None,
    response_metadata: dict[str, Any] | None = None,
) -> Any:
    class _M:
        pass

    m = _M()
    m.content = "回答"
    if usage_metadata is not None:
        m.usage_metadata = usage_metadata
    else:
        # langchain messages always expose the attribute; an empty dict means "not reported"
        m.usage_metadata = {}
    m.response_metadata = response_metadata or {}
    return m


class CacheHitAccountingTests(unittest.TestCase):
    def test_reads_cache_hits_from_langchain_usage_metadata(self):
        budget = TokenBudget()
        budget.record_llm_call(
            _msg(
                usage_metadata={
                    "input_tokens": 1554,
                    "output_tokens": 3,
                    "total_tokens": 1557,
                    "input_token_details": {"cache_read": 1024, "cache_creation": 0},
                }
            )
        )
        self.assertEqual(budget.cached_tokens, 1024)
        self.assertEqual(budget.prompt_tokens, 1554)

    def test_reads_cache_hits_from_the_raw_gateway_usage_block(self):
        """Gateways that do not populate the LangChain details still report it in usage."""
        budget = TokenBudget()
        budget.record_llm_call(
            _msg(
                response_metadata={
                    "token_usage": {
                        "prompt_tokens": 800,
                        "completion_tokens": 10,
                        "total_tokens": 810,
                        "prompt_tokens_details": {"cached_tokens": 512},
                    }
                }
            )
        )
        self.assertEqual(budget.cached_tokens, 512)
        self.assertEqual(budget.total_tokens, 810)

    def test_no_cache_reported_means_zero_without_breaking_token_accounting(self):
        budget = TokenBudget()
        budget.record_llm_call(
            _msg(usage_metadata={"input_tokens": 20, "output_tokens": 5, "total_tokens": 25})
        )
        self.assertEqual(budget.cached_tokens, 0)
        self.assertEqual(budget.total_tokens, 25)

    def test_a_zero_cache_read_in_metadata_is_not_overridden_by_a_stale_block(self):
        budget = TokenBudget()
        budget.record_llm_call(
            _msg(
                usage_metadata={
                    "input_tokens": 100,
                    "output_tokens": 1,
                    "total_tokens": 101,
                    "input_token_details": {"cache_read": 0},
                },
                response_metadata={
                    "token_usage": {
                        "prompt_tokens_details": {"cached_tokens": 999},
                    }
                },
            )
        )
        self.assertEqual(budget.cached_tokens, 0)

    def test_reads_response_metadata_cache_when_usage_metadata_lacks_details(self):
        budget = TokenBudget()
        budget.record_llm_call(
            _msg(
                usage_metadata={
                    "input_tokens": 800,
                    "output_tokens": 10,
                    "total_tokens": 810,
                },
                response_metadata={
                    "token_usage": {
                        "prompt_tokens_details": {"cached_tokens": 512},
                    }
                },
            )
        )
        self.assertEqual(budget.cached_tokens, 512)
        self.assertEqual(budget.total_tokens, 810)

    def test_reads_deepseek_prompt_cache_hit_tokens_when_usage_metadata_lacks_details(self):
        budget = TokenBudget()
        budget.record_llm_call(
            _msg(
                usage_metadata={
                    "input_tokens": 600,
                    "output_tokens": 20,
                    "total_tokens": 620,
                },
                response_metadata={
                    "token_usage": {
                        "prompt_cache_hit_tokens": 384,
                    }
                },
            )
        )
        self.assertEqual(budget.cached_tokens, 384)

    def test_negative_or_malformed_values_are_ignored(self):
        budget = TokenBudget()
        budget.record_llm_call(
            _msg(
                usage_metadata={
                    "input_tokens": 10,
                    "output_tokens": 1,
                    "total_tokens": 11,
                    "input_token_details": {"cache_read": "many"},
                }
            )
        )
        budget.record_llm_call(
            _msg(
                usage_metadata={
                    "input_tokens": 10,
                    "output_tokens": 1,
                    "total_tokens": 11,
                    "input_token_details": "not a dict",
                }
            )
        )
        self.assertEqual(budget.cached_tokens, 0)

    def test_cache_hits_accumulate_across_calls(self):
        budget = TokenBudget()
        for cached in (100, 200, 300):
            budget.record_llm_call(
                _msg(
                    usage_metadata={
                        "input_tokens": 500,
                        "output_tokens": 1,
                        "total_tokens": 501,
                        "input_token_details": {"cache_read": cached},
                    }
                )
            )
        self.assertEqual(budget.cached_tokens, 600)
        self.assertEqual(budget.usage_summary()["cached_tokens"], 600)


class BudgetExportTests(unittest.TestCase):
    def test_usage_summary_and_to_dict_carry_every_counter(self):
        budget = TokenBudget(max_total_tokens=1000)
        budget.record_llm_call(
            _msg(
                usage_metadata={
                    "input_tokens": 100,
                    "output_tokens": 10,
                    "total_tokens": 110,
                    "input_token_details": {"cache_read": 64},
                }
            )
        )
        for key in ("prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens"):
            self.assertIn(key, budget.usage_summary())
            self.assertIn(key, budget.to_dict())
        self.assertEqual(budget.to_dict()["cached_tokens"], 64)

    def test_to_dict_then_from_dict_round_trips_the_counters(self):
        """A run resumed from a checkpoint must not lose its cache accounting."""
        budget = TokenBudget(max_total_tokens=2000, reserve_for_synthesis=100)
        budget.record_llm_call(
            _msg(
                usage_metadata={
                    "input_tokens": 300,
                    "output_tokens": 20,
                    "total_tokens": 320,
                    "input_token_details": {"cache_read": 256},
                }
            )
        )
        restored = TokenBudget.from_dict(budget.to_dict())
        self.assertEqual(restored.to_dict(), budget.to_dict())
        self.assertEqual(restored.cached_tokens, 256)

    def test_from_dict_tolerates_state_saved_before_cache_accounting_existed(self):
        old_state = {
            "max_total_tokens": 1000,
            "reserve_for_synthesis": 3000,
            "prompt_tokens": 50,
            "completion_tokens": 5,
            "total_tokens": 55,
            "estimated_calls": 0,
        }
        restored = TokenBudget.from_dict(old_state)
        self.assertEqual(restored.total_tokens, 55)
        self.assertEqual(restored.cached_tokens, 0)

    def test_budget_limits_are_unaffected_by_cache_hits(self):
        """Cached tokens are already inside the prompt count; they must not be added again."""
        budget = TokenBudget(max_total_tokens=100, reserve_for_synthesis=0)
        budget.record_llm_call(
            _msg(
                usage_metadata={
                    "input_tokens": 80,
                    "output_tokens": 10,
                    "total_tokens": 90,
                    "input_token_details": {"cache_read": 80},
                }
            )
        )
        self.assertEqual(budget.total_tokens, 90)
        self.assertEqual(budget.remaining_tokens, 10)
        self.assertTrue(budget.can_continue_loop())


class UsageAccountingTests(unittest.TestCase):
    def test_usage_falls_back_to_estimation_when_the_model_reports_none(self):
        budget = TokenBudget()
        budget.record_llm_call(_msg())
        self.assertGreater(budget.total_tokens, 0)
        self.assertEqual(budget.estimated_calls, 1)
        self.assertEqual(budget.cached_tokens, 0)


if __name__ == "__main__":
    unittest.main()
