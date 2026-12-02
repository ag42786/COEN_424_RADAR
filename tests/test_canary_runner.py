"""Canary runner: pool format, contract checks, criteria maths and stage control.

No AWS and no network: stage control runs against a fake client.
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "canary"))

import runner  # noqa: E402

CRITERIA = runner.load_json(runner.CRITERIA_FILE)


def good_body(**overrides):
    body = {
        "run_id": "2026-01-01T00:00:00Z", "domain": "a.com", "brand": "b.com", "risk_tier": "low", "confidence": "high",
        "recommended_action": "monitor", "summary": "s", "evidence": ["finding and why it matters"],
        "tools_called": ["check_registration"], "duration_ms": 5, "input_tokens": 0, "output_tokens": 0,
        "error": None, "report_markdown": "# r",
    }
    body.update(overrides)
    return body


def record(entry_id, tier, version="v2", status=200, problems=None, stored_match=True):
    return {"entry_id": entry_id, "status": status, "version": version, "tier": tier, "problems": problems or [],
            "stored_match": stored_match}


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.entries = runner.load_json(runner.POOL_FILE)["entries"]

    def test_pool_file_is_well_formed(self):
        self.assertEqual(runner.pool_problems(self.entries), [])

    def test_pool_covers_every_tier_band_the_canary_needs(self):
        top = {e["expected"][1] for e in self.entries}
        self.assertTrue({"benign", "low", "medium", "high", "critical"} <= top | {"benign", "low"})
        self.assertIn("critical", top)   # a real threat case, not only benign ones

    def test_fixture_entries_name_known_fixture_kinds(self):
        kinds = {e["candidate"].split(":", 1)[1] for e in self.entries if e["candidate"].startswith("fixture:")}
        self.assertEqual(kinds, {"critical", "high", "medium", "redirect"})

    def test_reversed_or_unknown_bands_are_rejected(self):
        bad = [{"id": "x", "candidate": "a", "brand": "b", "expected": ["high", "low"]},
               {"id": "y", "candidate": "a", "brand": "b", "expected": ["low", "severe"]}]
        self.assertEqual(len(runner.pool_problems(bad)), 2)

    def test_band_membership(self):
        self.assertTrue(runner.in_band("low", ["benign", "low"]))
        self.assertFalse(runner.in_band("high", ["benign", "low"]))
        self.assertFalse(runner.in_band(None, ["benign", "low"]))


class ContractTests(unittest.TestCase):
    def test_a_valid_response_has_no_problems(self):
        self.assertEqual(runner.contract_problems(good_body()), [])

    def test_each_kind_of_breakage_is_reported(self):
        cases = {
            "version leak": good_body(version="v2"),
            "missing key": {k: v for k, v in good_body().items() if k != "summary"},
            "bad tier": good_body(risk_tier="severe"),
            "bad confidence": good_body(confidence="certain"),
            "bad action": good_body(recommended_action="panic"),
            "empty evidence": good_body(evidence=[]),
            "non-string evidence": good_body(evidence=[{"a": 1}]),
            "error set": good_body(error="AuthenticationError"),
            "no report": good_body(report_markdown=""),
            "run_id leaks suffix": good_body(run_id="2026-01-01T00:00:00Z#v2"),
        }
        for name, body in cases.items():
            with self.subTest(name):
                self.assertTrue(runner.contract_problems(body), name)


class CorrectnessTests(unittest.TestCase):
    REFERENCE = {"a": {"tier": "low"}, "b": {"tier": "critical"}}

    def test_within_one_and_severe_are_counted_against_v1(self):
        stats = runner.correctness_stats([
            record("a", "low"), record("a", "medium"),      # equal, one apart -> within one
            record("a", "high"),                             # two apart -> neither within nor severe
            record("b", "benign"),                           # four apart -> severe
        ], self.REFERENCE)
        self.assertEqual((stats["paired"], stats["within_one"], stats["severe"]), (4, 2, 1))
        self.assertEqual(stats["severe_cases"], [("b", "benign", "critical")])

    def test_only_v2_responses_are_judged(self):
        stats = runner.correctness_stats([record("a", "low", version="v1"), record("a", "low", status=500)], self.REFERENCE)
        self.assertEqual(stats["v2_ok_responses"], 0)
        self.assertIsNone(stats["within_one_pct"])

    def test_contract_validity_needs_no_problems_and_a_matching_stored_row(self):
        stats = runner.correctness_stats([
            record("a", "low"), record("a", "low", problems=["x"]), record("a", "low", stored_match=False)], self.REFERENCE)
        self.assertEqual((stats["v2_ok_responses"], stats["contract_valid"]), (3, 1))

    def test_unpaired_entries_are_ignored_not_failed(self):
        stats = runner.correctness_stats([record("zzz", "low")], self.REFERENCE)
        self.assertEqual(stats["paired"], 0)


class JudgeTests(unittest.TestCase):
    def metrics(self, **v2):
        base = {"requests": 40, "failures": 0, "p95_ms": 20000, "mean_input_tokens": 8000,
                "mean_output_tokens": 900, "cost_per_request_usd": 0.04}
        base.update(v2)
        return {"v1": {"requests": 40, "failures": 0, "p95_ms": 3000}, "v2": base}

    def correctness(self, **overrides):
        stats = {"v2_ok_responses": 40, "contract_valid": 40, "contract_valid_pct": 100.0, "paired": 40, "within_one": 36,
                 "within_one_pct": 90.0, "severe": 0, "severe_pct": 0.0, "severe_cases": []}
        stats.update(overrides)
        return stats

    def decide(self, metrics, correctness):
        return runner.decision(runner.judge(metrics, correctness, CRITERIA))

    def test_all_criteria_met_promotes(self):
        self.assertEqual(self.decide(self.metrics(), self.correctness()), "PROMOTE")

    def test_any_single_violation_rolls_back(self):
        cases = {
            "availability": (self.metrics(failures=4), self.correctness()),                # 10% > 5%
            "latency": (self.metrics(p95_ms=60000), self.correctness()),
            "contract": (self.metrics(), self.correctness(contract_valid_pct=90.0)),
            "agreement": (self.metrics(), self.correctness(within_one_pct=70.0)),
            "severe": (self.metrics(), self.correctness(severe_pct=10.0)),
            "cost": (self.metrics(cost_per_request_usd=0.15), self.correctness()),
            "tokens": (self.metrics(mean_input_tokens=20000), self.correctness()),
        }
        for name, (m, c) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.decide(m, c), "ROLLBACK")

    def test_too_few_requests_is_inconclusive_not_a_pass(self):
        self.assertEqual(self.decide(self.metrics(requests=3), self.correctness(v2_ok_responses=3, paired=3)), "INCONCLUSIVE")

    def test_missing_metrics_are_inconclusive(self):
        self.assertEqual(self.decide({"v1": {}, "v2": {}}, self.correctness()), "INCONCLUSIVE")

    def test_a_failure_outranks_missing_data(self):
        self.assertEqual(self.decide(self.metrics(p95_ms=99999, cost_per_request_usd=None), self.correctness()), "ROLLBACK")


class ScheduleTests(unittest.TestCase):
    ENTRIES = [{"id": str(i)} for i in range(13)]

    def test_is_deterministic_for_a_seed(self):
        self.assertEqual(runner.schedule(self.ENTRIES, 50, 1), runner.schedule(self.ENTRIES, 50, 1))
        self.assertNotEqual(runner.schedule(self.ENTRIES, 50, 1), runner.schedule(self.ENTRIES, 50, 2))

    def test_every_entry_is_hit_evenly(self):
        counts = {}
        for entry in runner.schedule(self.ENTRIES, 13 * 4, 7):
            counts[entry["id"]] = counts.get(entry["id"], 0) + 1
        self.assertEqual(set(counts.values()), {4})


class StageTests(unittest.TestCase):
    def stage(self, canary=None):
        client = MagicMock()
        client.get_stage.return_value = {"deploymentId": "d1", "variables": {"fn": "v1fn"}, "canarySettings": canary}
        session = MagicMock()
        session.client.return_value = client
        return runner.Stage(session, "api", "prod", "v1fn", "v2fn"), client

    def test_first_canary_creates_a_deployment_with_the_override(self):
        stage, client = self.stage()
        stage.set_canary(10, "v2fn")
        kwargs = client.create_deployment.call_args.kwargs
        self.assertEqual(kwargs["canarySettings"], {"percentTraffic": 10.0, "stageVariableOverrides": {"fn": "v2fn"}, "useStageCache": False})
        client.update_stage.assert_not_called()

    def test_stepping_an_existing_canary_only_patches_the_percentage(self):
        stage, client = self.stage({"percentTraffic": 10, "deploymentId": "c1", "stageVariableOverrides": {"fn": "v2fn"}})
        stage.set_canary(25, "v2fn")
        client.create_deployment.assert_not_called()
        self.assertEqual(client.update_stage.call_args.kwargs["patchOperations"],
                         [{"op": "replace", "path": "/canarySettings/percentTraffic", "value": "25"}])

    def test_promote_swaps_the_deployment_and_variable_and_drops_the_canary(self):
        stage, client = self.stage({"percentTraffic": 50, "deploymentId": "c1", "stageVariableOverrides": {"fn": "v2fn"}})
        self.assertEqual(stage.promote(), "v2fn")
        ops = client.update_stage.call_args.kwargs["patchOperations"]
        self.assertEqual(ops, [{"op": "replace", "path": "/deploymentId", "value": "c1"},
                               {"op": "replace", "path": "/variables/fn", "value": "v2fn"},
                               {"op": "remove", "path": "/canarySettings"}])

    def test_promote_without_a_canary_refuses(self):
        stage, _ = self.stage()
        with self.assertRaises(SystemExit):
            stage.promote()


if __name__ == "__main__":
    unittest.main()
