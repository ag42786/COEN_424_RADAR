"""Lambda entry point for the v2 triage agent.

The agent is imported only for valid analysis requests. Preflight and invalid
requests do not need secrets or model access.

Event shape, either direct or wrapped by API Gateway:
    {"domain": "paypa1-secure.com", "brand": "paypal.com"}
"""

import base64
import binascii
import json
import logging
import os
import time

import metrics
import storage

logger = logging.getLogger(__name__)

VERSION = "v2"  # metrics dimension only - never returned to the client


def triage_domain(*args, **kwargs):
    # Python caches the module after the first analysis in each warm instance.
    from agent import triage_domain as run
    return run(*args, **kwargs)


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
            # Public, credential-free demo API. Set ALLOWED_ORIGIN to a single
            # frontend origin if desired. CORS is not API authentication.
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

    # quiet=False so the tool trail lands in CloudWatch Logs, which is the only
    # window into what the agent decided once this is running unattended.
    try:
        result = triage_domain(domain, brand, quiet=False)
    except Exception:
        logger.exception("Triage failed")
        metrics.record_request(VERSION, 500, started)
        return _response(500, {"error": "Analysis failed. Please try again later."})

    try:
        run_id = storage.save_run(result)
    except Exception:
        # The verdict is still valid even if persistence failed - return it,
        # but make the storage failure loud rather than silently dropping it.
        logger.exception("Could not store triage result")
        metrics.record_request(VERSION, 500, started, result)
        return _response(
            500,
            {
                "error": "Analysis completed, but saving the result failed. Download the report to keep a copy.",
                "verdict": result.get("verdict"),
                "domain": result.get("domain", domain),
                "brand": result.get("brand", brand),
                "report_markdown": result.get("markdown"),
            },
        )

    verdict = result.get("verdict") or {}
    metrics.record_request(VERSION, 200, started, result)
    return _response(
        200,
        {
            # No "version" field, and the "#<version>" suffix is stripped from
            # run_id: a client must not be able to tell which implementation
            # (v1 or v2) served the request. Both stay in the DynamoDB record.
            "run_id": storage.public_run_id(run_id),
            "domain": result["domain"],
            "brand": result["brand"],
            "risk_tier": verdict.get("risk_tier"),
            "confidence": verdict.get("confidence"),
            "recommended_action": verdict.get("recommended_action"),
            "summary": verdict.get("summary"),
            "evidence": verdict.get("evidence"),
            "tools_called": [call["name"] for call in result.get("trail") or []],
            "duration_ms": result.get("duration_ms"),
            "input_tokens": result.get("input_tokens"),
            "output_tokens": result.get("output_tokens"),
            "error": result.get("error"),
            # The full document, not just the verdict fields above - so
            # calling this from SwaggerHub's Try It Out shows everything a
            # local run would produce, not a summary of it.
            "report_markdown": result.get("markdown"),
        },
    )
