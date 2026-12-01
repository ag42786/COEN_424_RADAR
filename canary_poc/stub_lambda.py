"""Static stand-in for a triage Lambda, used only to prove the canary split.

Deployed twice, as coen424-poc-v1 and coen424-poc-v2, differing only in the
VERSION environment variable. It makes no external calls and costs nothing, so
the traffic split can be exercised without touching the real agent, Anthropic,
VirusTotal or DynamoDB.

Response shape mirrors the real API (see openapi.yaml TriageResult), minus the
"version" field - a client must not be able to tell which version served it.
The label is carried in `summary` here purely so the POC can count the split;
in the real v1 that text should be an ordinary summary.
"""

import json
import os

VERSION = os.environ.get("VERSION", "unknown")


def handler(event, context):
    return {
        "statusCode": 200,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
            "Cache-Control": "no-store",
        },
        "body": json.dumps(
            {
                "run_id": f"poc#{VERSION}",
                "domain": "example-login.com",
                "brand": "example.com",
                "risk_tier": "low",
                "confidence": "low",
                "recommended_action": "monitor",
                "summary": f"STUB {VERSION} response",
                "evidence": [],
                "tools_called": [],
                "duration_ms": 1,
                "input_tokens": 0,
                "output_tokens": 0,
                "error": None,
                "report_markdown": f"# stub {VERSION}",
            }
        ),
    }
