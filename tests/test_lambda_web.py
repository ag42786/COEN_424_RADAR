"""Handler tests with no AWS or model calls: python -m unittest discover -s tests."""

import base64
import json
import os
import unittest
from unittest.mock import patch

import lambda_function


class WebHandlerTests(unittest.TestCase):
    def setUp(self):
        self.run_patch = patch.object(lambda_function, "triage_domain")
        self.run = self.run_patch.start()
        self.store_patch = patch.object(lambda_function.storage, "save_run", return_value="saved-run")
        self.store = self.store_patch.start()
        self.addCleanup(self.run_patch.stop)
        self.addCleanup(self.store_patch.stop)
        self.run.return_value = {
            "domain": "example.com", "brand": "brand.com", "version": "v2",
            "verdict": {"risk_tier": "low"}, "markdown": "# Test report",
        }

    def call(self, event):
        response = lambda_function.lambda_handler(event, None)
        self.assertIn("Access-Control-Allow-Origin", response["headers"])
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")
        return response["statusCode"], json.loads(response["body"])

    def test_preflight_never_runs_analysis(self):
        for event in ({"httpMethod": "OPTIONS"}, {"requestContext": {"http": {"method": "OPTIONS"}}}):
            self.assertEqual(self.call(event)[0], 200)
        self.run.assert_not_called()
        self.store.assert_not_called()

    def test_invalid_bodies_do_not_run_analysis(self):
        for body in ("{bad", "[]", "null", "42", '"hello"', '{"domain":123,"brand":"x"}', '{}', '{"domain":" ","brand":"x"}'):
            with self.subTest(body=body):
                self.assertEqual(self.call({"body": body})[0], 400)
        self.run.assert_not_called()

    def test_proxy_base64_and_direct_requests(self):
        payload = {"domain": "example.com", "brand": "brand.com"}
        events = [payload, {"body": json.dumps(payload)}, {
            "body": base64.b64encode(json.dumps(payload).encode()).decode(), "isBase64Encoded": True,
        }]
        for event in events:
            status, body = self.call(event)
            self.assertEqual(status, 200)
            self.assertEqual(body["report_markdown"], "# Test report")
            self.assertEqual(body["run_id"], "saved-run")

    def test_bad_base64(self):
        self.assertEqual(self.call({"body": "!!", "isBase64Encoded": True})[0], 400)
        self.run.assert_not_called()

    def test_storage_failure_preserves_report(self):
        self.store.side_effect = RuntimeError("private service details")
        with self.assertLogs(lambda_function.logger, level="ERROR"):
            status, body = self.call({"domain": "example.com", "brand": "brand.com"})
        self.assertEqual(status, 500)
        self.assertEqual(body["report_markdown"], "# Test report")
        self.assertNotIn("private service details", body["error"])

    def test_model_failure_returns_cors_error(self):
        self.run.side_effect = RuntimeError("private service details")
        with self.assertLogs(lambda_function.logger, level="ERROR"):
            status, body = self.call({"domain": "example.com", "brand": "brand.com"})
        self.assertEqual(status, 500)
        self.assertNotIn("private service details", body["error"])
        self.store.assert_not_called()

    def test_origin_can_be_configured(self):
        with patch.dict("os.environ", {"ALLOWED_ORIGIN": "https://demo.pages.dev"}):
            response = lambda_function.lambda_handler({"httpMethod": "OPTIONS"}, None)
            self.assertEqual(response["headers"]["Access-Control-Allow-Origin"], "https://demo.pages.dev")

    def test_v1_is_selected_by_server_environment(self):
        self.run_patch.stop()
        with patch.dict(os.environ, {"TRIAGE_VERSION": "v1"}):
            with patch("baseline.triage_domain", return_value={"version": "v1"}) as v1:
                self.assertEqual(
                    lambda_function.triage_domain("example.com", "brand.com", quiet=True),
                    {"version": "v1"},
                )
        v1.assert_called_once_with("example.com", "brand.com", quiet=True)

    def test_v2_remains_the_default(self):
        self.run_patch.stop()
        with patch.dict(os.environ) as environment:
            environment.pop("TRIAGE_VERSION", None)
            with patch("agent.triage_domain", return_value={"version": "v2"}) as v2:
                self.assertEqual(
                    lambda_function.triage_domain("example.com", "brand.com", quiet=True),
                    {"version": "v2"},
                )
        v2.assert_called_once_with("example.com", "brand.com", quiet=True)


if __name__ == "__main__":
    unittest.main()
