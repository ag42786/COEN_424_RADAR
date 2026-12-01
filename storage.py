"""Persist a triage run to DynamoDB.

Table: coen424-triage-runs, partition key `domain`, sort key `run_id`.

run_id is "<assessed_at>#<version>", which makes runs for one domain sort
chronologically for free and puts a v1/v2 pair for the same moment next to each
other - useful later when the two versions are compared directly.
"""

import os

TABLE_NAME = os.environ.get("TRIAGE_TABLE", "coen424-triage-runs")

_table = None


def _get_table():
    global _table
    if _table is None:
        import boto3

        _table = boto3.resource("dynamodb").Table(TABLE_NAME)
    return _table


def public_run_id(run_id: str) -> str:
    """The run_id as a client should see it: without the "#<version>" suffix.

    The stored key keeps the suffix (it makes a v1/v2 pair sort together), but
    returning it would tell a client which version answered. Both versions'
    handlers return this instead of the raw key.
    """
    return run_id.partition("#")[0]


def build_item(result: dict) -> dict:
    """Shape a triage result into the DynamoDB item."""
    verdict = result.get("verdict") or {}
    run_id = f"{result['assessed_at']}#{result['version']}"

    return {
        "domain": result["domain"],
        "run_id": run_id,
        "version": result["version"],
        "model": result.get("model"),
        "brand": result["brand"],
        "assessed_at": result["assessed_at"],
        # Verdict fields are promoted to top-level attributes so they can be
        # queried directly rather than dug out of the rendered markdown.
        "risk_tier": verdict.get("risk_tier"),
        "confidence": verdict.get("confidence"),
        "recommended_action": verdict.get("recommended_action"),
        "summary": verdict.get("summary"),
        "evidence": verdict.get("evidence") or [],
        "verdict_recorded": bool(verdict),
        "tools_called": [call["name"] for call in result.get("trail") or []],
        "trail": result.get("trail") or [],
        "duration_ms": result.get("duration_ms"),
        "input_tokens": result.get("input_tokens"),
        "output_tokens": result.get("output_tokens"),
        "error": result.get("error"),
        # The rendered document, kept alongside the structured fields so there
        # is a human-readable artifact without regenerating it.
        "report_markdown": result.get("markdown"),
    }


def save_run(result: dict) -> str:
    """Write one triage run. Returns the run_id."""
    item = build_item(result)
    _get_table().put_item(Item=item)
    return item["run_id"]
