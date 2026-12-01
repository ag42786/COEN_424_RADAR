"""v1 placeholder handler tests, plus the contract it must share with v2.

The canary only works if a client cannot tell the versions apart, so the
important checks compare v1 and v2 directly: same validation, same headers,
same response keys, and neither response may reveal the version.
"""

import json
import unittest
from unittest.mock import patch

import report
import storage
from _load import load_handler

v1 = load_handler("v1")
v2 = load_handler("v2")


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


class V1PlaceholderTests(unittest.TestCase):
    def test_valid_request_returns_full_response(self):
        response, body = call(v1, {"domain": "paypa1-secure.com", "brand": "paypal.com"})
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(body["domain"], "paypa1-secure.com")
        self.assertEqual(body["brand"], "paypal.com")
        self.assertIn(body["risk_tier"], {"critical", "high", "medium", "low", "benign"})
        self.assertIn(body["confidence"], {"high", "medium", "low"})
        self.assertIn(body["recommended_action"], {"takedown_request", "escalate_to_analyst", "monitor", "no_action"})
        self.assertTrue(body["report_markdown"])

    def test_response_does_not_reveal_version(self):
        _, body = call(v1, {"domain": "example.com", "brand": "brand.com"})
        self.assertNotIn("version", body)

    def test_invalid_bodies_are_rejected(self):
        for body in ("{bad", "[]", "null", "42", '{"domain":123,"brand":"x"}', "{}", '{"domain":" ","brand":"x"}'):
            with self.subTest(body=body):
                self.assertEqual(call(v1, {"body": body})[0]["statusCode"], 400)

    def test_preflight(self):
        self.assertEqual(call(v1, {"httpMethod": "OPTIONS"})[0]["statusCode"], 200)


class V1V2ContractTests(unittest.TestCase):
    """Same request in, same shape out, whichever version answers."""

    def setUp(self):
        run = patch.object(v2, "triage_domain")
        store = patch.object(v2.storage, "save_run", return_value="2026-01-01T00:00:00Z#v2")  # the raw stored key
        self.run = run.start()
        store.start()
        self.addCleanup(run.stop)
        self.addCleanup(store.stop)
        self.run.return_value = {
            "domain": "example.com", "brand": "brand.com", "version": "v2",
            "verdict": {"risk_tier": "low", "confidence": "high", "recommended_action": "no_action",
                        "summary": "s", "evidence": ["e"]},
            "trail": [], "markdown": "# r", "duration_ms": 1, "input_tokens": 1, "output_tokens": 1, "error": None,
        }

    def test_success_response_has_same_keys(self):
        event = {"domain": "example.com", "brand": "brand.com"}
        _, b1 = call(v1, event)
        _, b2 = call(v2, event)
        self.assertEqual(set(b2), set(b1))

    def test_neither_response_reveals_the_version(self):
        event = {"domain": "example.com", "brand": "brand.com"}
        for module in (v1, v2):
            with self.subTest(module=module.__name__):
                response, body = call(module, event)
                self.assertNotIn("version", body)
                self.assertNotIn("#", body["run_id"])
                text = response["body"].lower()
                self.assertNotIn("v2", text)
                self.assertNotIn("claude", text)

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

    def test_same_headers(self):
        event = {"domain": "example.com", "brand": "brand.com"}
        r1, _ = call(v1, event)
        r2, _ = call(v2, event)
        self.assertEqual(r1["headers"], r2["headers"])

    def test_same_status_and_error_body_for_bad_input(self):
        for event in ({}, {"domain": "x"}, {"domain": " ", "brand": "y"}):
            with self.subTest(event=event):
                r1, b1 = call(v1, event)
                r2, b2 = call(v2, event)
                self.assertEqual((r1["statusCode"], b1), (r2["statusCode"], b2))


if __name__ == "__main__":
    unittest.main()
