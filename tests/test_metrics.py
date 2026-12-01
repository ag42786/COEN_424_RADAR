"""Per-version metrics: record format, and which handler outcomes get recorded."""

import io
import json
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import metrics
from _load import load_handler

v1 = load_handler("v1")
v2 = load_handler("v2")

EVENT = {"domain": "example.com", "brand": "brand.com"}
V2_RESULT = {
    "domain": "example.com", "brand": "brand.com", "version": "v2",
    "verdict": {"risk_tier": "low", "confidence": "high", "recommended_action": "no_action",
                "summary": "s", "evidence": ["e"]},
    "trail": [], "markdown": "# r", "duration_ms": 1, "input_tokens": 7800, "output_tokens": 800, "error": None,
}


class RecordFormatTests(unittest.TestCase):
    def test_emf_envelope(self):
        record = metrics.build_record("v2", 200, 1234.56, 7800, 800, now_ms=1)
        spec = record["_aws"]["CloudWatchMetrics"][0]
        self.assertEqual(spec["Namespace"], "Coen424/Triage")
        self.assertEqual(spec["Dimensions"], [["Version"]])
        self.assertEqual({m["Name"] for m in spec["Metrics"]},
                         {"Requests", "Failures", "LatencyMs", "InputTokens", "OutputTokens"})
        # every declared metric must have a value at the top level, or CloudWatch drops it
        for m in spec["Metrics"]:
            self.assertIn(m["Name"], record)
        self.assertEqual(record["Version"], "v2")
        self.assertEqual((record["Requests"], record["InputTokens"], record["OutputTokens"]), (1, 7800, 800))

    def test_failures_are_5xx_only(self):
        for status, failed in ((200, 0), (400, 0), (500, 1), (502, 1), (504, 1)):
            with self.subTest(status=status):
                self.assertEqual(metrics.build_record("v2", status, 1)["Failures"], failed)

    def test_ten_metrics_stay_within_free_tier(self):
        # 5 metrics x 2 versions. Adding one means paying for the extras.
        self.assertEqual(len(metrics.build_record("v1", 200, 1)["_aws"]["CloudWatchMetrics"][0]["Metrics"]) * 2, 10)

    def test_emit_prints_one_parseable_line(self):
        out = io.StringIO()
        with redirect_stdout(out):
            metrics.emit("v1", 200, 5.0)
        lines = out.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["Version"], "v1")

    def test_record_request_measures_elapsed_time_and_tokens(self):
        with patch.object(metrics, "emit") as emit:
            metrics.record_request("v2", 200, time.monotonic() - 2.0, {"input_tokens": 5, "output_tokens": 7})
        version, status, latency_ms, tokens_in, tokens_out = emit.call_args.args
        self.assertEqual((version, status, tokens_in, tokens_out), ("v2", 200, 5, 7))
        self.assertGreaterEqual(latency_ms, 2000)

    def test_missing_tokens_count_as_zero(self):
        with patch.object(metrics, "emit") as emit:
            metrics.record_request("v1", 200, time.monotonic(), None)
        self.assertEqual(emit.call_args.args[3:], (0, 0))

    def test_metrics_failure_never_reaches_the_caller(self):
        with patch.object(metrics, "emit", side_effect=RuntimeError("boom")):
            with self.assertLogs(metrics.logger, level="ERROR"):
                metrics.record_request("v2", 200, time.monotonic())  # must not raise


class HandlerRecordingTests(unittest.TestCase):
    def setUp(self):
        emit = patch.object(metrics, "emit")
        self.emit = emit.start()
        self.addCleanup(emit.stop)
        run = patch.object(v2, "triage_domain", return_value=dict(V2_RESULT))
        # v1 gets a stub engine too, or its handler would run real lookups.
        run1 = patch.object(v1, "triage_domain", return_value=dict(V2_RESULT, version="v1"))
        store = patch.object(v2.storage, "save_run", return_value="2026-01-01T00:00:00Z#v2")
        self.run, self.store = run.start(), store.start()
        run1.start()
        self.addCleanup(run.stop)
        self.addCleanup(run1.stop)
        self.addCleanup(store.stop)

    def recorded(self):
        return [call.args for call in self.emit.call_args_list]

    def test_v2_success_records_200_with_tokens(self):
        self.assertEqual(v2.lambda_handler(EVENT, None)["statusCode"], 200)
        (version, status, _, tokens_in, tokens_out), = self.recorded()
        self.assertEqual((version, status, tokens_in, tokens_out), ("v2", 200, 7800, 800))

    def test_v2_model_failure_records_a_500(self):
        self.run.side_effect = RuntimeError("down")
        with self.assertLogs(v2.logger, level="ERROR"):
            self.assertEqual(v2.lambda_handler(EVENT, None)["statusCode"], 500)
        (version, status, *_), = self.recorded()
        self.assertEqual((version, status), ("v2", 500))

    def test_v2_storage_failure_records_a_500_with_tokens(self):
        self.store.side_effect = RuntimeError("ddb")
        with self.assertLogs(v2.logger, level="ERROR"):
            self.assertEqual(v2.lambda_handler(EVENT, None)["statusCode"], 500)
        (version, status, _, tokens_in, _), = self.recorded()
        self.assertEqual((version, status, tokens_in), ("v2", 500, 7800))

    def test_invalid_input_and_preflight_are_not_recorded(self):
        for handler in (v1, v2):
            for event in ({}, {"domain": " ", "brand": "x"}, {"httpMethod": "OPTIONS"}):
                handler.lambda_handler(event, None)
        self.assertEqual(self.recorded(), [])

    def test_v1_success_records_200_under_its_own_version(self):
        self.assertEqual(v1.lambda_handler(EVENT, None)["statusCode"], 200)
        (version, status, *_), = self.recorded()
        self.assertEqual((version, status), ("v1", 200))

    def test_recording_does_not_change_the_response_body(self):
        body = json.loads(v2.lambda_handler(EVENT, None)["body"])
        self.assertNotIn("version", body)


if __name__ == "__main__":
    unittest.main()
