"""Render a triage run to a markdown report.

The verdict arrives already structured - submit_verdict constrains its shape -
so formatting is a deterministic step the code owns. The model is never asked
to format a document, only to decide what belongs in one.
"""

import datetime as dt
import json
import re
from pathlib import Path

REPORTS_DIR = Path(__file__).resolve().parent / "reports"


def _slug(value: str) -> str:
    """Filesystem-safe slug.

    Whitelist-only on purpose: the candidate domain reaches this from the
    command line, and a hostile value must not be able to escape REPORTS_DIR.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "unknown"


def _pretty(payload: str) -> str:
    try:
        return json.dumps(json.loads(payload), indent=2)
    except (TypeError, ValueError):
        return str(payload)


def render(
    candidate: str,
    brand: str,
    verdict: dict | None,
    trail: list[dict],
    raw_results: list[tuple[str, str]] | None = None,
    error: str | None = None,
) -> str:
    generated = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [f"# Domain triage: `{candidate}`", ""]

    rows = [
        ("Candidate", f"`{candidate}`"),
        ("Brand", f"`{brand}`"),
    ]
    if verdict:
        rows += [
            ("Risk tier", f"**{str(verdict.get('risk_tier', '?')).upper()}**"),
            ("Confidence", str(verdict.get("confidence", "?"))),
            ("Recommended action", f"`{verdict.get('recommended_action', '?')}`"),
        ]
    else:
        rows.append(("Risk tier", "**NO VERDICT RECORDED**"))
    # Deliberately no "produced by" row: the report must read the same whichever
    # version (v1 or v2) served the request. Which version and model produced a
    # run is recorded in the DynamoDB item, not in the document.
    rows += [("Generated (UTC)", generated)]

    lines += ["| Field | Value |", "| --- | --- |"]
    lines += [f"| {label} | {value} |" for label, value in rows]
    lines.append("")

    if error:
        lines += [
            "## Run error",
            "",
            "The agent did not complete this run:",
            "",
            "```",
            error,
            "```",
            "",
        ]

    if verdict:
        lines += ["## Summary", "", str(verdict.get("summary", "_none provided_")), ""]

        evidence = verdict.get("evidence") or []
        lines += ["## Evidence", ""]
        lines += [f"- {item}" for item in evidence] or ["_none provided_"]
        lines.append("")
    elif not error:
        lines += [
            "## Summary",
            "",
            "The agent finished without calling `submit_verdict`, so no structured "
            "verdict was produced. For canary purposes this counts as a correctness "
            "failure, not merely a missing report.",
            "",
        ]

    lines += ["## Investigation trail", ""]
    if trail:
        lines.append("Tools the agent chose to call, in order:")
        lines.append("")
        for index, call in enumerate(trail, start=1):
            name = call.get("name")
            if name == "submit_verdict":
                # Its arguments are the Summary and Evidence sections above -
                # repeating them here just buries the trail.
                lines.append(f"{index}. `submit_verdict(...)` — recorded the verdict above")
                continue
            arguments = json.dumps(call.get("input", {}), sort_keys=True)
            if len(arguments) > 160:
                arguments = arguments[:157] + "..."
            lines.append(f"{index}. `{name}({arguments})`")
    else:
        lines.append("_No tools were called._")
    lines.append("")

    if raw_results:
        lines += [
            "## Raw tool output",
            "",
            "What the tools actually returned, for checking the evidence above "
            "against the underlying data.",
            "",
        ]
        for name, payload in raw_results:
            lines += [
                "<details>",
                f"<summary><code>{name}</code></summary>",
                "",
                "```json",
                _pretty(payload),
                "```",
                "",
                "</details>",
                "",
            ]

    lines += ["---", "", "_COEN 424 brand-impersonation triage._", ""]
    return "\n".join(lines)


def write_markdown(markdown: str, domain: str) -> Path:
    """Save already-rendered markdown to reports/ and return the path.

    Local use only. Lambda's filesystem is read-only outside /tmp, so the
    Lambda path stores the same string in DynamoDB instead of calling this.
    """
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = REPORTS_DIR / f"{_slug(domain)}-{stamp}.md"
    path.write_text(markdown, encoding="utf-8")
    return path
