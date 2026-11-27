"""DNS and RDAP registration lookups. Free, unmetered, no API key required."""

import datetime as dt

import requests
from anthropic import beta_tool

from ._common import (
    API_USER_AGENT,
    HTTP_TIMEOUT,
    normalize_domain,
    ok,
    problem,
    resolve_records,
)

# rdap.org is the IANA bootstrap service - it redirects to whichever registry
# actually runs RDAP for the TLD, so one URL covers most gTLDs.
RDAP_URL = "https://rdap.org/domain/{domain}"


def _rdap_event(data: dict, action: str) -> str | None:
    for event in data.get("events") or []:
        if event.get("eventAction") == action:
            return event.get("eventDate")
    return None


def _rdap_registrar(data: dict) -> str | None:
    for entity in data.get("entities") or []:
        if "registrar" not in (entity.get("roles") or []):
            continue
        vcard = entity.get("vcardArray") or []
        if len(vcard) > 1:
            for field in vcard[1]:
                if isinstance(field, list) and field and field[0] == "fn":
                    return field[-1]
        return entity.get("handle")
    return None


def _mail_servers(records: list[str]) -> list[str]:
    """Drop RFC 7505 "null MX" entries (an exchange of "."), which declare that
    a domain accepts no mail - the exact opposite of what has_mx should signal.
    """
    servers = []
    for record in records:
        _, _, exchange = record.partition(" ")
        if exchange.strip():
            servers.append(record.strip())
    return servers


def _age_days(iso_date: str | None) -> int | None:
    if not iso_date:
        return None
    try:
        parsed = dt.datetime.fromisoformat(iso_date.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return (dt.datetime.now(dt.timezone.utc) - parsed).days


def _rdap(domain: str) -> dict:
    try:
        response = requests.get(
            RDAP_URL.format(domain=domain),
            headers={"User-Agent": API_USER_AGENT, "Accept": "application/rdap+json"},
            timeout=HTTP_TIMEOUT,
        )
    except requests.RequestException as exc:
        return {"rdap_status": "error", "rdap_reason": str(exc)}

    if response.status_code == 404:
        return {"rdap_status": "not_found"}
    if response.status_code != 200:
        return {"rdap_status": "error", "rdap_reason": f"HTTP {response.status_code}"}

    try:
        data = response.json()
    except ValueError:
        return {"rdap_status": "error", "rdap_reason": "registry returned non-JSON"}

    registered_on = _rdap_event(data, "registration")
    return {
        "rdap_status": "ok",
        "registrar": _rdap_registrar(data),
        "registered_on": registered_on,
        "age_days": _age_days(registered_on),
        "last_changed": _rdap_event(data, "last changed"),
        "expires_on": _rdap_event(data, "expiration"),
    }


@beta_tool
def check_registration(domain: str) -> str:
    """Check whether a domain is registered, how its DNS is set up, and how old it is.

    Call this FIRST on any candidate. It is free and unmetered, and its result
    tells you whether the rate-limited tools are worth spending: a domain that
    does not resolve rarely justifies further lookups.

    Args:
        domain: Bare domain to check, e.g. "paypa1.com" (no scheme, no path).
    Returns:
        JSON with: resolves, ip_addresses, has_mx (the domain is configured to
        handle mail, so it can send phishing from a convincing address),
        mail_servers, nameservers, registrar, registered_on, and age_days.

        A very low age_days is one of the strongest signals available - a
        lookalike registered days ago is typically staged for an imminent
        campaign and has not been reported anywhere yet.
    """
    domain = normalize_domain(domain)
    if not domain:
        return problem("error", "no domain supplied")

    addresses, failure = resolve_records(domain, "A")
    if failure == "nxdomain":
        return ok(
            domain=domain,
            resolves=False,
            registered=False,
            note="NXDOMAIN - no DNS record exists for this name",
        )

    mx_records, _ = resolve_records(domain, "MX")
    mail_servers = _mail_servers(mx_records)
    nameservers, _ = resolve_records(domain, "NS")

    return ok(
        domain=domain,
        resolves=bool(addresses),
        resolution_issue=failure,
        ip_addresses=addresses,
        has_mx=bool(mail_servers),
        mail_servers=mail_servers,
        nameservers=nameservers,
        **_rdap(domain),
    )
