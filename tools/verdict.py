"""The agent's final, structured output.

Making the last step a tool call rather than free prose is deliberate: it
guarantees a parseable record with a constrained risk tier every run, which is
what the canary's correctness check compares against.
"""

import datetime as dt
from typing import Literal

from anthropic import beta_tool

from ._common import normalize_domain, ok


@beta_tool
def submit_verdict(
    domain: str,
    risk_tier: Literal["critical", "high", "medium", "low", "benign"],
    confidence: Literal["high", "medium", "low"],
    recommended_action: Literal[
        "takedown_request", "escalate_to_analyst", "monitor", "no_action"
    ],
    summary: str,
    evidence: list[str],
) -> str:
    """Record the final triage verdict. Call this exactly once, as the last step.

    Every triage must end here - this is what turns an investigation into a
    record the rest of the pipeline can store and compare. Do not summarise
    your findings in prose instead of calling it.

    Args:
        domain: The candidate domain this verdict is about.
        risk_tier: Overall risk. Reserve "critical" for a live credential-
            harvesting page impersonating the brand. Use "benign" only when the
            domain is demonstrably unrelated or legitimately brand-owned.
        confidence: How strongly the evidence you actually gathered supports
            that tier. Say "low" when tools were unavailable or signals
            conflicted, rather than inflating certainty.
        recommended_action: What a human should do next.
        summary: Two or three sentences a SOC analyst could act on without
            re-reading the raw tool output.
        evidence: A JSON array of strings, one per finding. Each element must
            be a plain string - never XML, markdown, or a numbered list packed
            into one item (no <item> tags, no embedded sub-lists). Within that
            constraint, write substantive findings, not clipped fragments: a
            full clause stating what was found AND why it matters, e.g.
            "Registered 261 days ago - a young registration for infrastructure
            claiming to be an established airline subsidiary", not just
            "Registered 261 days ago". Never include a finding no tool
            actually returned.
    """
    # Deliberately terse, and worded as a stop signal rather than as data.
    # Echoing the full verdict back invited the model to keep working with it:
    # one observed run re-recorded the same verdict nine times, costing 6x the
    # input tokens of a clean run. The caller reads the verdict from the tool
    # call's arguments, not from this return value, so nothing needs it here.
    return ok(
        verdict_recorded=True,
        domain=normalize_domain(domain),
        assessed_at=dt.datetime.now(dt.timezone.utc).isoformat(),
        message="Verdict recorded. The triage is complete - do not call any further tools.",
    )
