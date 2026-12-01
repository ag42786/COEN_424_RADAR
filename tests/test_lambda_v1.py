"""v1 handler tests, plus the contract it must share with v2.

The canary only works if a client cannot tell the versions apart, so the
important checks compare v1 and v2 directly: same validation, same headers,
same response keys, and neither response may reveal the version.

No test here touches the network or AWS: the engines and storage are patched,
except RoundTripTests, which runs the real baseline.py with its lookups stubbed.
"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import baseline
import report
import storage
from _load import load_handler

v1 = load_handler("v1")
v2 = load_handler("v2")

EVENT = {"domain": "paypa1-secure.com", "brand": "paypal.com"}


def result_for(version, **overrides):
    result = {
        "domain": "paypa1-secure.com", "brand": "paypal.com", "version": version,
        "verdict": {"risk_tier": "high", "confidence": "high", "recommended_action": "takedown_request",
                    "summary": "s", "evidence": ["e"]},
        "trail": [{"name": "check_registration", "input": {"domain": "paypa1-secure.com"}}],
        "raw_results": [], "markdown": "# r", "duration_ms": 5, "input_tokens": 0, "output_tokens": 0,
        "error": None, "assessed_at": "2026-01-01T00:00:00Z",
    }
    result.update(overrides)
    return result


def setUpModule():
    # Handlers print a metrics line per request; keep test output clean.
    global _emit_patch
    _emit_patch = patch.object(v2.metrics, "emit")
    _emit_patch.start()


def tearDownModule():
    _emit_patch.stop()


def call(module, event):
    response = module.lambda_handler(event, None)
    return response, json.loads(response["body"])


class V1HandlerTests(unittest.TestCase):
    def setUp(self):
        run = patch.object(v1, "triage_domain", return_value=result_for("v1"))
        store = patch.object(v1.storage, "save_run", return_value="2026-01-01T00:00:00Z#v1")
        self.run, self.store = run.start(), store.start()
        self.addCleanup(run.stop)
        self.addCleanup(store.stop)

    def test_valid_request_returns_full_response(self):
        response, body = call(v1, EVENT)
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual((body["domain"], body["brand"]), ("paypa1-secure.com", "paypal.com"))
        self.assertIn(body["risk_tier"], {"critical", "high", "medium", "low", "benign"})
        self.assertIn(body["confidence"], {"high", "medium", "low"})
        self.assertIn(body["recommended_action"], {"takedown_request", "escalate_to_analyst", "monitor", "no_action"})
        self.assertEqual(body["tools_called"], ["check_registration"])
        self.assertEqual(body["report_markdown"], "# r")
        self.run.assert_called_once_with("paypa1-secure.com", "paypal.com", quiet=False)

    def test_response_does_not_reveal_version(self):
        _, body = call(v1, EVENT)
        self.assertNotIn("version", body)
        self.assertEqual(body["run_id"], "2026-01-01T00:00:00Z")   # "#v1" stripped

    def test_result_is_stored_as_v1(self):
        call(v1, EVENT)
        stored = storage.build_item(self.store.call_args.args[0])
        self.assertEqual(stored["version"], "v1")
        self.assertTrue(stored["run_id"].endswith("#v1"))

    def test_input_is_stripped_before_the_engine_sees_it(self):
        call(v1, {"domain": "  paypa1-secure.com ", "brand": " paypal.com  "})
        self.run.assert_called_once_with("paypa1-secure.com", "paypal.com", quiet=False)

    def test_invalid_bodies_are_rejected_without_running_the_engine(self):
        for body in ("{bad", "[]", "null", "42", '{"domain":123,"brand":"x"}', "{}", '{"domain":" ","brand":"x"}'):
            with self.subTest(body=body):
                self.assertEqual(call(v1, {"body": body})[0]["statusCode"], 400)
        self.run.assert_not_called()

    def test_preflight_never_runs_the_engine(self):
        self.assertEqual(call(v1, {"httpMethod": "OPTIONS"})[0]["statusCode"], 200)
        self.run.assert_not_called()
        self.store.assert_not_called()

    def test_engine_failure_returns_500_without_leaking_details(self):
        self.run.side_effect = RuntimeError("private service details")
        with self.assertLogs(v1.logger, level="ERROR"):
            response, body = call(v1, EVENT)
        self.assertEqual(response["statusCode"], 500)
        self.assertNotIn("private service details", body["error"])
        self.store.assert_not_called()

    def test_storage_failure_preserves_the_report(self):
        self.store.side_effect = RuntimeError("private service details")
        with self.assertLogs(v1.logger, level="ERROR"):
            response, body = call(v1, EVENT)
        self.assertEqual(response["statusCode"], 500)
        self.assertEqual(body["report_markdown"], "# r")
        self.assertNotIn("private service details", body["error"])


class RoundTripTests(unittest.TestCase):
    """The real baseline.py result must fit the handler and storage unchanged."""

    def stub(self, payload):
        return SimpleNamespace(func=lambda **kwargs: json.dumps(payload))

    def test_baseline_result_flows_through_handler_and_storage(self):
        # NXDOMAIN needs only the registration lookup, so this runs fully offline.
        with patch.object(baseline, "check_registration", self.stub({"status": "ok", "resolves": False})), \
             patch.object(v1.storage, "save_run", return_value="2026-01-01T00:00:00Z#v1") as save:
            response, body = call(v1, {"domain": "no-such-lookalike.example", "brand": "example.com"})
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(body["tools_called"], ["check_registration"])
        self.assertEqual((body["input_tokens"], body["output_tokens"]), (0, 0))
        self.assertNotIn("version", body)
        item = storage.build_item(save.call_args.args[0])
        self.assertEqual((item["version"], item["model"]), ("v1", "deterministic rules"))
        self.assertTrue(item["verdict_recorded"])


class V1V2ContractTests(unittest.TestCase):
    """Same request in, same shape out, whichever version answers."""

    def setUp(self):
        for module, version in ((v1, "v1"), (v2, "v2")):
            run = patch.object(module, "triage_domain", return_value=result_for(version))
            run.start()
            self.addCleanup(run.stop)
        # v1 and v2 share the one storage module, so patching it once covers both.
        store = patch.object(v2.storage, "save_run", return_value="2026-01-01T00:00:00Z#v2")
        store.start()
        self.addCleanup(store.stop)

    def test_success_response_has_same_keys(self):
        _, b1 = call(v1, EVENT)
        _, b2 = call(v2, EVENT)
        self.assertEqual(set(b2), set(b1))

    def test_neither_response_reveals_the_version(self):
        for module in (v1, v2):
            with self.subTest(module=module.__name__):
                response, body = call(module, EVENT)
                self.assertNotIn("version", body)
                self.assertNotIn("#", body["run_id"])
                text = response["body"].lower()
                self.assertNotIn("v2", text)
                self.assertNotIn("claude", text)

    def test_same_headers(self):
        r1, _ = call(v1, EVENT)
        r2, _ = call(v2, EVENT)
        self.assertEqual(r1["headers"], r2["headers"])

    def test_same_status_and_error_body_for_bad_input(self):
        for event in ({}, {"domain": "x"}, {"domain": " ", "brand": "y"}):
            with self.subTest(event=event):
                r1, b1 = call(v1, event)
                r2, b2 = call(v2, event)
                self.assertEqual((r1["statusCode"], b1), (r2["statusCode"], b2))

    def test_stored_run_id_keeps_version_but_public_one_hides_it(self):
        self.assertEqual(storage.public_run_id("2026-01-01T00:00:00Z#v2"), "2026-01-01T00:00:00Z")
        self.assertEqual(storage.public_run_id("placeholder"), "placeholder")
        item = storage.build_item({
            "domain": "a.com", "brand": "b.com", "version": "v2", "model": "m",
            "assessed_at": "2026-01-01T00:00:00Z", "verdict": {},
        })
        self.assertEqual(item["run_id"], "2026-01-01T00:00:00Z#v2")
        self.assertEqual((item["version"], item["model"]), ("v2", "m"))

    def test_report_does_not_name_the_producer(self):
        text = report.render("a.com", "b.com", {"risk_tier": "low"}, [], [], None).lower()
        self.assertNotIn("produced by", text)
        self.assertNotIn("v2", text)
        self.assertNotIn("claude", text)


if __name__ == "__main__":
    unittest.main()
