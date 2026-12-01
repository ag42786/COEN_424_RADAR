"""Per-version request metrics for the canary, as CloudWatch Embedded Metric Format.

A client cannot tell v1 from v2 (that is the point of the facade), and API
Gateway cannot split its own metrics by Lambda target, so each handler reports
its own outcome. Printing one EMF JSON line to stdout is all it takes: Lambda
ships stdout to CloudWatch Logs, and CloudWatch turns EMF lines into metrics
with no extra permissions and no API calls from the function.

Namespace  Coen424/Triage, dimension Version (v1 | v2). Metrics per request:

    Requests       1
    Failures       1 if the response was HTTP 5xx, else 0
    LatencyMs      handler time for the analysis
    InputTokens    model input tokens (0 for v1)
    OutputTokens   model output tokens (0 for v1)

Five metrics x two versions = ten custom metrics, which is the size of the
CloudWatch free tier. Add more and the extras are billed, so add deliberately.

Only analysis outcomes are recorded. Preflight and invalid-input (400) requests
are not availability signals for either version.

Nothing here may break a response: every failure is swallowed.
"""

import json
import logging
import time

NAMESPACE = "Coen424/Triage"
DIMENSION = "Version"

_METRICS = [
    ("Requests", "Count"),
    ("Failures", "Count"),
    ("LatencyMs", "Milliseconds"),
    ("InputTokens", "Count"),
    ("OutputTokens", "Count"),
]

logger = logging.getLogger(__name__)


def build_record(version: str, status: int, latency_ms: float,
                 input_tokens: int = 0, output_tokens: int = 0,
                 now_ms: int | None = None) -> dict:
    """The EMF document for one request."""
    return {
        "_aws": {
            "Timestamp": int(time.time() * 1000) if now_ms is None else now_ms,
            "CloudWatchMetrics": [{
                "Namespace": NAMESPACE,
                "Dimensions": [[DIMENSION]],
                "Metrics": [{"Name": name, "Unit": unit} for name, unit in _METRICS],
            }],
        },
        DIMENSION: version,
        "Requests": 1,
        "Failures": 1 if status >= 500 else 0,
        "LatencyMs": round(latency_ms, 1),
        "InputTokens": int(input_tokens or 0),
        "OutputTokens": int(output_tokens or 0),
        # Properties (not metrics): searchable in Logs Insights, free.
        "Status": status,
    }


def emit(version: str, status: int, latency_ms: float,
         input_tokens: int = 0, output_tokens: int = 0) -> None:
    print(json.dumps(build_record(version, status, latency_ms, input_tokens, output_tokens)), flush=True)


def record_request(version: str, status: int, started: float, result: dict | None = None) -> None:
    """Record one analysis outcome. `started` is a time.monotonic() value."""
    try:
        result = result or {}
        emit(
            version,
            status,
            (time.monotonic() - started) * 1000,
            result.get("input_tokens") or 0,
            result.get("output_tokens") or 0,
        )
    except Exception:  # metrics must never affect the response
        logger.exception("Could not emit metrics")
