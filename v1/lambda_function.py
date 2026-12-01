"""v1 (deterministic microservice) Lambda entry point - PLACEHOLDER.

Deployed as coen424-triage-v1-agent. This returns a fixed, valid response so the
API Gateway canary can be wired up and tested before the real v1 exists. It makes
no external calls and writes nothing to DynamoDB.

The contract it must keep (same as v2, so a client cannot tell them apart):
  - Request:  {"domain": "...", "brand": "..."}   (direct or API Gateway proxy)
  - 400 for missing/non-string/blank domain or brand, 200 with the fields below
  - Same CORS and Cache-Control headers
  - Do NOT add a "version" field to the response body. Version belongs in the
    stored DynamoDB record only. Return storage.public_run_id(run_id) as the
    response's run_id (it strips the "#v1" suffix from the stored key).

To replace this with the real v1:
  1. Run the lookups (tools.<name>.func(...), which skip the model) and apply a
     fixed rule set to produce risk_tier / confidence / recommended_action.
  2. Build a result dict shaped like agent.triage_domain()'s, with
     version="v1", and call storage.save_run(result) so v1 rows land in the same
     table as v2.
  3. If you import tools/, add their dependencies to v1/requirements.txt and
     add "tools" to the v1 entry in build_lambda.ps1.
"""

import base64
import binascii
import json
import logging
import os
import time

import metrics

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

VERSION = "v1"  # metrics dimension only - never returned to the client


def _payload(event) -> dict:
    """Accept both a direct invoke and an API Gateway proxy event."""
    if isinstance(event, dict) and "body" in event:
        body = event["body"]
        if event.get("isBase64Encoded") and isinstance(body, str):
            try:
                body = base64.b64decode(body, validate=True).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError):
                return {}
        if isinstance(body, str):
            try:
                body = json.loads(body or "{}")
            except json.JSONDecodeError:
                return {}
        return body if isinstance(body, dict) else {}
    return event if isinstance(event, dict) else {}


def _response(status: int, body: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": os.environ.get("ALLOWED_ORIGIN", "*"),
            "Access-Control-Allow-Methods": "POST,OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type,Authorization,X-Api-Key",
            "Cache-Control": "no-store",
        },
        "body": json.dumps(body, default=str),
    }


def lambda_handler(event, context):
    if isinstance(event, dict):
        method = event.get("httpMethod") or (event.get("requestContext") or {}).get("http", {}).get("method")
        if method == "OPTIONS":
            return _response(200, {})

    payload = _payload(event)
    domain = payload.get("domain")
    brand = payload.get("brand")

    if not isinstance(domain, str) or not isinstance(brand, str):
        return _response(400, {"error": "both 'domain' and 'brand' must be non-empty strings"})

    domain = domain.strip()
    brand = brand.strip()

    if not domain or not brand:
        return _response(400, {"error": "both 'domain' and 'brand' are required"})

    started = time.monotonic()

    # The only way to tell which function served a request, for the POC. It goes
    # to CloudWatch Logs, never into the response.
    logger.info("v1 placeholder served %s vs %s", domain, brand)

    # The real v1 must do the same around its analysis: record the outcome
    # (500 on failure, 200 on success) and pass the result so tokens are counted.
    metrics.record_request(VERSION, 200, started)

    summary = "Placeholder v1 response: deterministic triage is not implemented yet."
    return _response(
        200,
        {
            "run_id": "placeholder",
            "domain": domain,
            "brand": brand,
            "risk_tier": "medium",
            "confidence": "low",
            "recommended_action": "monitor",
            "summary": summary,
            "evidence": ["No checks were run; this is a fixed placeholder verdict."],
            "tools_called": [],
            "duration_ms": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "error": None,
            "report_markdown": (
                f"# Domain triage: `{domain}`\n\n"
                f"| Field | Value |\n| --- | --- |\n"
                f"| Candidate | `{domain}` |\n| Brand | `{brand}` |\n"
                f"| Risk tier | **MEDIUM** |\n| Confidence | low |\n\n"
                f"## Summary\n\n{summary}\n"
            ),
        },
    )
