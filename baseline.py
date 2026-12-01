"""Deterministic v1 domain triage using the existing investigation tools."""

import datetime as dt
import difflib
import json
import time
from urllib.parse import urlparse

import report
import secrets_loader
from tools import (
    analyze_content,
    check_domain_reputation,
    check_ip_reputation,
    check_registration,
    compare_to_brand,
    inspect_certificate,
    normalize_domain,
    read_website,
)

secrets_loader.load()

VERSION = "v1"


def _call_tool(name, tool, arguments, trail, raw_results, errors):
    """Call the undecorated tool function and retain its exact output."""
    trail.append({"name": name, "input": arguments})
    try:
        output = tool.func(**arguments)
    except Exception as exc:
        output = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"}
        errors.append(f"{name} failed: {type(exc).__name__}: {exc}")

    payload = output if isinstance(output, str) else json.dumps(output, default=str)
    raw_results.append((name, payload))
    try:
        parsed = json.loads(payload)
    except (TypeError, ValueError):
        errors.append(f"{name} returned invalid JSON")
        return None
    if not isinstance(parsed, dict):
        errors.append(f"{name} returned a non-object result")
        return None
    return parsed


def _first_label(domain):
    return normalize_domain(domain).split(".", 1)[0]


def _domain_similarity(candidate, brand):
    return difflib.SequenceMatcher(
        None, _first_label(candidate), _first_label(brand)
    ).ratio()


def _assess(candidate, brand, results):
    registration = results.get("check_registration") or {}
    website = results.get("read_website") or {}
    comparison = results.get("compare_to_brand") or {}
    reputation = results.get("check_domain_reputation") or {}
    scan = results.get("analyze_content") or {}

    resolves = registration.get("resolves")
    reachable = website.get("reachable")
    has_password = website.get("has_password_field") is True
    has_form = isinstance(website.get("form_count"), (int, float)) and website["form_count"] > 0
    favicon_match = comparison.get("favicon_match") is True
    domain_similarity = _domain_similarity(candidate, brand)
    mentions_brand = comparison.get("candidate_mentions_brand") is True
    title_similarity = comparison.get("title_similarity")
    try:
        title_similarity = float(title_similarity) if title_similarity is not None else 0.0
    except (TypeError, ValueError):
        title_similarity = 0.0
    malicious_vendors = reputation.get("malicious_vendors")
    try:
        malicious_vendors = int(malicious_vendors or 0)
    except (TypeError, ValueError):
        malicious_vendors = 0
    flagged_vendors = reputation.get("flagged_vendors")
    flagged_count = len(flagged_vendors) if isinstance(flagged_vendors, list) else 0
    urlscan_malicious = scan.get("urlscan_malicious") is True
    age_days = registration.get("age_days")
    recently_registered = (
        isinstance(age_days, (int, float)) and 0 <= age_days <= 30
    )

    evidence = []
    if resolves is False:
        evidence.append("The registration lookup reports that the candidate does not currently resolve.")
        evidence.append("Website, certificate, brand-comparison, and reputation checks were skipped because the candidate did not resolve.")
    elif resolves is True:
        evidence.append("The registration lookup reports that the candidate resolves.")
    if isinstance(age_days, (int, float)):
        evidence.append(f"The candidate registration is {int(age_days)} days old; age is supporting context, not a verdict by itself.")
    if reachable is True:
        evidence.append("The website lookup reports that the candidate is reachable.")
    elif reachable is False:
        evidence.append("The website lookup reports that the candidate is unreachable; this does not establish that it is harmless.")
    if has_password:
        evidence.append("The website contains a password field, indicating credential collection.")
    if website.get("form_count"):
        evidence.append(f"The website contains {website['form_count']} form(s); a form alone is not proof of phishing.")
    if comparison.get("favicon_match") is True:
        evidence.append("The candidate and brand website use matching favicons, a copied-brand-asset signal.")
    if comparison.get("favicon_match") is False:
        evidence.append("The comparison found no matching favicon.")
    if domain_similarity >= 0.72:
        evidence.append(
            f"The candidate and brand first domain labels have {domain_similarity:.0%} character similarity; this is supporting context only."
        )
    if mentions_brand:
        evidence.append("The candidate page text mentions the brand domain.")
    if isinstance(comparison.get("title_similarity"), (int, float)):
        evidence.append(f"The page titles have {comparison['title_similarity']:.0%} similarity.")
    if malicious_vendors:
        evidence.append(f"VirusTotal reports {malicious_vendors} malicious vendor detection(s).")
    if flagged_count and not malicious_vendors:
        evidence.append(f"VirusTotal returned {flagged_count} flagged vendor result(s).")
    if urlscan_malicious:
        evidence.append("The browser scan reports a malicious overall verdict.")
    if reputation and reputation.get("known_to_virustotal") is False:
        evidence.append("VirusTotal has no record for the domain; absence from the service is not evidence of safety.")

    # Rule order: live credential collection plus a copied favicon is the
    # strongest combination; other brand-linked credential/copy signals are
    # high risk; one strong signal or independent vendor detections are medium.
    exact_brand = candidate == brand
    final_host = normalize_domain(urlparse(website.get("final_url") or "").netloc)
    reputation_clear = (
        "check_domain_reputation" not in results
        or (
            reputation.get("status") == "ok"
            and reputation.get("known_to_virustotal") is True
            and malicious_vendors == 0
            and flagged_count == 0
        )
    )
    scan_clear = (
        "analyze_content" not in results
        or (
            scan.get("status") == "ok"
            and scan.get("urlscan_malicious") is False
        )
    )
    clean_exact_brand = (
        exact_brand
        and reachable is True
        and website.get("has_password_field") is False
        and reputation_clear
        and scan_clear
    )
    redirected_to_brand = (
        reachable is True
        and website.get("redirected_off_domain") is True
        and final_host == brand
        and website.get("has_password_field") is False
        and not favicon_match
        and reputation_clear
        and scan_clear
    )

    if exact_brand and (malicious_vendors or flagged_count or urlscan_malicious):
        risk = "medium"
    elif not exact_brand and has_password and favicon_match:
        risk = "critical"
    elif not exact_brand and (
        (has_password and (
            favicon_match
            or domain_similarity >= 0.72
            or mentions_brand
            or title_similarity >= 0.70
            or malicious_vendors >= 2
        ))
        or (
            favicon_match
            and (
                domain_similarity >= 0.72
                or mentions_brand
                or title_similarity >= 0.70
            )
        )
    ):
        risk = "high"
    elif not exact_brand and (
        has_password
        or favicon_match
        or malicious_vendors >= 2
        or flagged_count >= 2
        or urlscan_malicious
        or (
            recently_registered
            and domain_similarity >= 0.72
            and has_form
        )
    ):
        risk = "medium"
    elif clean_exact_brand or redirected_to_brand:
        risk = "benign"
    else:
        risk = "low"

    unavailable = []
    called_tools = set(results)
    required_fields = {
        "check_registration": ("resolves",),
        "read_website": ("reachable",),
        "inspect_certificate": ("certificate_valid",),
        "compare_to_brand": ("candidate_reachable",),
    }
    for tool_name, fields in required_fields.items():
        if tool_name not in called_tools:
            continue
        result = results.get(tool_name)
        if result is None:
            unavailable.append(f"{tool_name} returned no usable result")
        elif result.get("status") != "ok":
            unavailable.append(f"{tool_name} returned status {result.get('status', 'unknown')}")
        elif any(field not in result for field in fields):
            unavailable.append(f"{tool_name} omitted expected information")
    if registration.get("status") == "ok" and resolves is True and not isinstance(age_days, (int, float)):
        unavailable.append("registration age was unavailable")
    if website.get("status") == "ok" and reachable is True and "has_password_field" not in website:
        unavailable.append("website lookup omitted whether a password field is present")
    if comparison.get("status") == "ok" and comparison.get("candidate_reachable") is True:
        if "brand_reachable" not in comparison:
            unavailable.append("brand comparison omitted whether the brand site was reachable")
        elif comparison.get("brand_reachable") is False:
            unavailable.append("brand comparison could not fetch the legitimate brand site")
        else:
            expected_comparison = ("favicon_match", "title_similarity", "candidate_mentions_brand")
            if any(field not in comparison for field in expected_comparison):
                unavailable.append("brand comparison omitted one or more comparison signals")
    if reputation.get("status") == "ok" and reputation.get("known_to_virustotal") is True:
        if "malicious_vendors" not in reputation or "flagged_vendors" not in reputation:
            unavailable.append("VirusTotal omitted vendor reputation counts")
    if scan.get("status") == "ok" and scan.get("urlscan_malicious") is None:
        unavailable.append("browser scan did not return an overall verdict")
    if reputation.get("known_to_virustotal") is False:
        unavailable.append("VirusTotal has no catalogued results for this domain")
    for tool_name, result in results.items():
        if not isinstance(result, dict):
            continue
        if result.get("status") in ("unavailable", "rate_limited", "error"):
            unavailable.append(
                f"{tool_name} is {result['status']}: {result.get('reason', 'no reason supplied')}"
            )
    for item in unavailable:
        evidence.append(f"Information limitation: {item}.")

    if unavailable or resolves is False or reachable is False:
        confidence = "low"
    elif risk in ("critical", "high") or risk == "benign":
        confidence = "high"
    else:
        confidence = "medium"

    action = {
        "critical": "takedown_request",
        "high": "takedown_request",
        "medium": "escalate_to_analyst",
        "low": "monitor",
        "benign": "no_action",
    }[risk]
    summary = {
        "critical": "The reachable candidate collects passwords and copies the brand favicon. Treat this as an active impersonation threat and request takedown.",
        "high": "Multiple independent signals link the candidate to the brand and indicate credential collection or copied content. Escalate promptly and consider takedown.",
        "medium": "At least one meaningful risk signal was observed, but the available evidence is not conclusive. Have an analyst review the findings.",
        "low": "The available checks did not establish a strong impersonation signal. Continue monitoring; missing or unavailable evidence is not proof of safety.",
        "benign": "The candidate is the supplied brand domain or redirects to it without observed credential collection or threat detections.",
    }[risk]
    if not evidence:
        evidence.append("The investigation returned no usable evidence.")

    return {
        "risk_tier": risk,
        "confidence": confidence,
        "recommended_action": action,
        "summary": summary,
        "evidence": evidence,
    }


def triage_domain(candidate: str, brand: str, *, quiet: bool = False) -> dict:
    """Run the same input/output contract as v2 using fixed deterministic rules."""
    candidate = normalize_domain(candidate)
    brand = normalize_domain(brand)
    started = time.monotonic()
    trail = []
    raw_results = []
    results = {}
    errors = []

    def run(name, tool, **arguments):
        results[name] = _call_tool(name, tool, arguments, trail, raw_results, errors)
        if not quiet:
            print(f"  -> {name}")
        return results[name]

    registration = run("check_registration", check_registration, domain=candidate)
    if registration is None or registration.get("resolves") is not False:
        run("read_website", read_website, domain=candidate)
        website = results.get("read_website") or {}
        if registration is not None and registration.get("resolves") is True:
            run("inspect_certificate", inspect_certificate, domain=candidate)
            run("compare_to_brand", compare_to_brand, candidate=candidate, brand=brand)
        elif website and website.get("reachable") is True:
            run("inspect_certificate", inspect_certificate, domain=candidate)
            run("compare_to_brand", compare_to_brand, candidate=candidate, brand=brand)

        comparison = results.get("compare_to_brand") or {}
        similarity = _domain_similarity(candidate, brand)
        try:
            title_similarity = float(comparison.get("title_similarity") or 0)
        except (TypeError, ValueError):
            title_similarity = 0
        suspected = candidate != brand and (
            website.get("has_password_field") is True
            or comparison.get("favicon_match") is True
            or (
                similarity >= 0.72
                and (
                    comparison.get("candidate_mentions_brand") is True
                    or title_similarity >= 0.70
                )
            )
        )
        if suspected:
            run("check_domain_reputation", check_domain_reputation, domain=candidate)
            if registration and registration.get("resolves") is True:
                run("check_ip_reputation", check_ip_reputation, domain=candidate)
            run("analyze_content", analyze_content, domain=candidate)

    verdict = _assess(candidate, brand, results)
    error = "; ".join(errors) or None
    return {
        "domain": candidate,
        "brand": brand,
        "version": VERSION,
        "verdict": verdict,
        "trail": trail,
        "raw_results": raw_results,
        "markdown": report.render(
            candidate,
            brand,
            verdict,
            trail,
            raw_results,
            error,
        ),
        # Kept in the result (and so the stored record), not the report: the
        # document must read the same whichever version served the request.
        "model": "deterministic rules",
        "assessed_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "duration_ms": int((time.monotonic() - started) * 1000),
        "input_tokens": 0,
        "output_tokens": 0,
        "error": error,
    }
