"""Deterministic v1 tests using mocked tool results; no external APIs are called."""

import json
import unittest
from unittest.mock import patch

import baseline


TOOLS = (
    "check_registration",
    "read_website",
    "inspect_certificate",
    "compare_to_brand",
    "check_domain_reputation",
    "check_ip_reputation",
    "analyze_content",
)


def normal_results():
    return {
        "check_registration": {
            "status": "ok", "resolves": True, "age_days": 1200,
        },
        "read_website": {
            "status": "ok", "reachable": True, "has_password_field": False,
            "form_count": 0, "redirected_off_domain": False,
            "final_url": "https://example.net",
        },
        "inspect_certificate": {"status": "ok", "certificate_valid": True},
        "compare_to_brand": {
            "status": "ok", "candidate_reachable": True, "brand_reachable": True,
            "favicon_match": False, "title_similarity": 0.1,
            "candidate_mentions_brand": False,
        },
    }


class BaselineTests(unittest.TestCase):
    def run_with_results(self, results, candidate="example.net", brand="acme.com"):
        patches = []
        for name in TOOLS:
            tool = getattr(baseline, name)
            result = results.get(name)
            mocked = patch.object(
                tool, "func",
                side_effect=lambda _result=result, **_kwargs: (
                    json.dumps(_result) if _result is not None else None
                ),
            )
            patches.append(mocked)

        with patch("anthropic.Anthropic") as model_client:
            for mocked in patches:
                mocked.start()
                self.addCleanup(mocked.stop)
            outcome = baseline.triage_domain(candidate, brand, quiet=True)
            model_client.assert_not_called()
        return outcome

    def test_legitimate_or_low_risk_domain(self):
        result = self.run_with_results(normal_results())
        self.assertEqual(result["verdict"]["risk_tier"], "low")
        self.assertEqual(result["verdict"]["recommended_action"], "monitor")

    def test_password_collection_and_copied_favicon_are_critical(self):
        results = normal_results()
        results["check_registration"].update(age_days=2)
        results["read_website"].update(has_password_field=True, form_count=1)
        results["compare_to_brand"].update(
            favicon_match=True, title_similarity=0.9, candidate_mentions_brand=True,
        )
        results["check_domain_reputation"] = {
            "status": "ok", "malicious_vendors": 0, "flagged_vendors": [],
        }
        results["check_ip_reputation"] = {"status": "ok", "ip": "192.0.2.1"}
        results["analyze_content"] = {"status": "ok", "urlscan_malicious": True}

        result = self.run_with_results(results, "paypa1-secure.com", "paypal.com")
        self.assertEqual(result["verdict"]["risk_tier"], "critical")
        self.assertEqual(result["verdict"]["recommended_action"], "takedown_request")
        self.assertEqual(
            [call["name"] for call in result["trail"]],
            [
                "check_registration", "read_website", "inspect_certificate",
                "compare_to_brand", "check_domain_reputation",
                "check_ip_reputation", "analyze_content",
            ],
        )

    def test_password_with_a_brand_link_is_high_risk(self):
        results = normal_results()
        results["read_website"].update(has_password_field=True, form_count=1)
        results["compare_to_brand"].update(
            favicon_match=False, title_similarity=0.8, candidate_mentions_brand=True,
        )
        results["check_domain_reputation"] = {
            "status": "ok", "malicious_vendors": 0, "flagged_vendors": [],
        }
        results["check_ip_reputation"] = {"status": "ok"}
        results["analyze_content"] = {"status": "ok", "urlscan_malicious": False}

        result = self.run_with_results(results, "paypa1-secure.com", "paypal.com")
        self.assertEqual(result["verdict"]["risk_tier"], "high")
        self.assertEqual(result["verdict"]["recommended_action"], "takedown_request")

    def test_young_similar_domain_with_a_form_is_medium_risk(self):
        results = normal_results()
        results["check_registration"]["age_days"] = 10
        results["read_website"]["form_count"] = 1
        result = self.run_with_results(results, "paypa1.com", "paypal.com")
        self.assertEqual(result["verdict"]["risk_tier"], "medium")
        self.assertEqual(result["verdict"]["recommended_action"], "escalate_to_analyst")

    def test_unreachable_domain_is_not_marked_benign(self):
        result = self.run_with_results({
            "check_registration": {
                "status": "ok", "resolves": False, "registered": False,
            },
        }, "inactive-brand-lookalike.example", "brand.example")
        self.assertEqual(result["verdict"]["risk_tier"], "low")
        self.assertEqual(result["verdict"]["confidence"], "low")
        self.assertEqual(result["verdict"]["recommended_action"], "monitor")
        self.assertEqual([call["name"] for call in result["trail"]], ["check_registration"])

    def test_missing_and_unavailable_results_reduce_confidence(self):
        result = self.run_with_results({
            "check_registration": {"status": "unavailable", "reason": "RDAP unavailable"},
            "read_website": {"status": "error", "reason": "connection failed"},
        })
        self.assertEqual(result["verdict"]["confidence"], "low")
        self.assertTrue(any("Information limitation" in item for item in result["verdict"]["evidence"]))
        self.assertEqual(result["input_tokens"], 0)
        self.assertEqual(result["output_tokens"], 0)

    def test_identical_evidence_produces_identical_verdict(self):
        results = normal_results()
        first = self.run_with_results(results)
        second = self.run_with_results(results)
        self.assertEqual(first["verdict"], second["verdict"])

    def test_result_matches_v2_contract_without_model_tokens(self):
        result = self.run_with_results(normal_results())
        self.assertEqual(
            set(result),
            {
                "domain", "brand", "version", "model", "verdict", "trail", "raw_results",
                "markdown", "assessed_at", "duration_ms", "input_tokens",
                "output_tokens", "error",
            },
        )
        self.assertEqual(result["version"], "v1")
        self.assertEqual(result["input_tokens"], 0)
        self.assertEqual(result["output_tokens"], 0)
        self.assertEqual(result["model"], "deterministic rules")
        # The report must not reveal which version produced it.
        self.assertNotIn("Produced by", result["markdown"])
        self.assertNotIn("baseline.py", result["markdown"])


if __name__ == "__main__":
    unittest.main()
