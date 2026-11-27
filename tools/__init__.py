"""Tool suite for the brand-impersonation triage agent.

Each tool is a plain typed function wrapped by @beta_tool, which reads the
signature and docstring to build the schema Claude sees. The undecorated
function stays reachable as `check_registration.func(...)`, so v1's
deterministic pipeline can reuse the same lookups without going through the
model or the JSON round-trip.
"""

from ._common import normalize_domain
from .certificate import inspect_certificate
from .content import analyze_content, compare_to_brand, read_website
from .registration import check_registration
from .reputation import check_domain_reputation, check_ip_reputation
from .verdict import submit_verdict

# Ordered to mirror the intended escalation path: the four free, unmetered
# checks, then the rate-limited reputation lookups, then the quota-limited
# browser scan, then the verdict.
ALL_TOOLS = [
    check_registration,
    read_website,
    inspect_certificate,
    compare_to_brand,
    check_ip_reputation,
    check_domain_reputation,
    analyze_content,
    submit_verdict,
]

__all__ = [
    "ALL_TOOLS",
    "analyze_content",
    "check_domain_reputation",
    "check_ip_reputation",
    "check_registration",
    "compare_to_brand",
    "inspect_certificate",
    "normalize_domain",
    "read_website",
    "submit_verdict",
]
