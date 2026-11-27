"""Reputation lookups for a domain and for the infrastructure hosting it.

These are separate signals, not duplicates: the domain may be unknown to every
vendor while the IP behind it sits on a network with a long abuse history.
"""

import datetime as dt

import requests
from anthropic import beta_tool

from ._common import (
    API_USER_AGENT,
    HTTP_TIMEOUT,
    api_key,
    normalize_domain,
    ok,
    problem,
    resolve_records,
)

VIRUSTOTAL_URL = "https://www.virustotal.com/api/v3/domains/{domain}"
IPINFO_URL = "https://ipinfo.io/{ip}/json"


def _epoch_to_iso(value) -> str | None:
    if not value:
        return None
    try:
        return dt.datetime.fromtimestamp(int(value), dt.timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _flagged_vendors(results: dict, limit: int = 15) -> list[dict]:
    """Which specific vendors flagged something, and what they called it.

    The aggregate counts alone lose this - "3 vendors flag it" is much weaker
    evidence than "3 vendors independently call it phishing" versus "3 vendors
    disagree between phishing/malware/spam", which suggests noise rather than
    a real finding. Bounded since a busy domain can have dozens of hits.
    """
    flagged = [
        {"engine": name, "result": info.get("result")}
        for name, info in results.items()
        if info.get("category") in ("malicious", "suspicious")
    ]
    return flagged[:limit]


@beta_tool
def check_domain_reputation(domain: str) -> str:
    """Look up a domain against VirusTotal's aggregate of security vendors.

    Rate-limited (the free tier allows roughly 4 requests/minute, 500/day), so
    call it when the free signals leave the picture unclear or already suggest
    risk - not reflexively on every candidate.

    Args:
        domain: Bare domain, e.g. "paypa1.com".
    Returns:
        JSON with malicious/suspicious/harmless vendor counts, VirusTotal's own
        reputation score, assigned categories, and first-seen date.

        Read known_to_virustotal=false as informative, not reassuring: a domain
        no vendor has catalogued is usually new rather than safe. A freshly
        registered lookalike serving a credential form with zero detections is
        typically more urgent than one many vendors already flag, because the
        flagged one is known and already being handled elsewhere.

        flagged_vendors names which specific vendors flagged something and
        what they called it (phishing vs malware vs spam) - vendors agreeing
        on the same label is stronger evidence than the same count spread
        across disagreeing labels, which often means noise. has_popularity_rank
        is a strong legitimacy signal on its own: real brand sites are usually
        ranked by at least one of Majestic/Cisco Umbrella/Tranco; a phishing
        domain essentially never is, regardless of how old it looks.
    """
    domain = normalize_domain(domain)
    if not domain:
        return problem("error", "no domain supplied")

    key = api_key("VIRUSTOTAL_API_KEY")
    if not key:
        return problem(
            "unavailable",
            "VIRUSTOTAL_API_KEY is not set - proceed without it and say so in your evidence",
        )

    try:
        response = requests.get(
            VIRUSTOTAL_URL.format(domain=domain),
            headers={"x-apikey": key, "User-Agent": API_USER_AGENT},
            timeout=HTTP_TIMEOUT,
        )
    except requests.RequestException as exc:
        return problem("error", f"{type(exc).__name__}: {exc}")

    if response.status_code == 404:
        return ok(
            domain=domain,
            known_to_virustotal=False,
            note="No vendor has catalogued this domain - consistent with a recently registered name.",
        )
    if response.status_code == 429:
        return problem("rate_limited", "VirusTotal quota exhausted (free tier: ~4/minute, 500/day)")
    if response.status_code in (401, 403):
        return problem("unavailable", "VirusTotal rejected the API key")
    if response.status_code != 200:
        return problem("error", f"VirusTotal returned HTTP {response.status_code}")

    try:
        attributes = ((response.json() or {}).get("data") or {}).get("attributes") or {}
    except ValueError:
        return problem("error", "VirusTotal returned non-JSON")

    stats = attributes.get("last_analysis_stats") or {}
    popularity = attributes.get("popularity_ranks") or {}
    return ok(
        domain=domain,
        known_to_virustotal=True,
        malicious_vendors=stats.get("malicious"),
        suspicious_vendors=stats.get("suspicious"),
        harmless_vendors=stats.get("harmless"),
        undetected_vendors=stats.get("undetected"),
        flagged_vendors=_flagged_vendors(attributes.get("last_analysis_results") or {}),
        reputation_score=attributes.get("reputation"),
        community_votes=attributes.get("total_votes"),
        categories=attributes.get("categories"),
        tags=attributes.get("tags"),
        has_popularity_rank=bool(popularity),
        popularity_ranks=popularity,
        first_seen=_epoch_to_iso(attributes.get("creation_date")),
        last_analysed=_epoch_to_iso(attributes.get("last_analysis_date")),
    )


@beta_tool
def check_ip_reputation(domain: str) -> str:
    """Identify the network and hosting provider behind a domain.

    Answers a different question from check_domain_reputation: not "has anyone
    flagged this name" but "what kind of infrastructure is it sitting on". A
    lookalike hosted on a network known for abuse reads very differently from
    an identical one parked at a mainstream cloud or registrar.

    Args:
        domain: Bare domain, e.g. "paypa1.com".
    Returns:
        JSON with the resolved IP, reverse hostname, hosting organisation and
        ASN, and geographic location.
    """
    domain = normalize_domain(domain)
    if not domain:
        return problem("error", "no domain supplied")

    addresses, failure = resolve_records(domain, "A")
    if not addresses:
        return problem(
            "error",
            f"could not resolve an IP for this domain ({failure or 'no A record'})",
            domain=domain,
        )
    ip = addresses[0]

    token = api_key("IPINFO_TOKEN")
    url = IPINFO_URL.format(ip=ip) + (f"?token={token}" if token else "")

    try:
        response = requests.get(url, headers={"User-Agent": API_USER_AGENT}, timeout=HTTP_TIMEOUT)
    except requests.RequestException as exc:
        return problem("error", f"{type(exc).__name__}: {exc}", domain=domain, ip=ip)

    if response.status_code == 429:
        return problem(
            "rate_limited",
            "ipinfo.io rate limit reached (set IPINFO_TOKEN for a higher free allowance)",
            domain=domain,
            ip=ip,
        )
    if response.status_code != 200:
        return problem("error", f"ipinfo.io returned HTTP {response.status_code}", domain=domain, ip=ip)

    try:
        data = response.json() or {}
    except ValueError:
        return problem("error", "ipinfo.io returned non-JSON", domain=domain, ip=ip)

    # ipinfo returns org as a single "AS13335 Cloudflare, Inc." string.
    org = data.get("org") or ""
    asn, _, org_name = org.partition(" ")
    if not asn.startswith("AS"):
        asn, org_name = None, org

    return ok(
        domain=domain,
        ip=ip,
        all_ips=addresses,
        reverse_hostname=data.get("hostname"),
        hosting_org=org_name or None,
        asn=asn,
        country=data.get("country"),
        region=data.get("region"),
        city=data.get("city"),
    )
