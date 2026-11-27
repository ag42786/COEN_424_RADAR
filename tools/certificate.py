"""TLS certificate inspection. Free, no API key, no rate limit.

Standard practice in brand protection, and it answers a question DNS and RDAP
cannot: when was this site actually *stood up*. A domain registered eight years
ago whose certificate was issued three days ago has just been re-provisioned -
a pattern registration age alone reads as reassuringly old.

The certificate's Subject Alternative Names are the other prize: one cert
covering several lookalike names exposes the rest of a campaign's
infrastructure in a single lookup.
"""

import datetime as dt
import socket
import ssl

from anthropic import beta_tool
from cryptography import x509
from cryptography.x509.oid import NameOID

from ._common import normalize_domain, ok, problem

TLS_TIMEOUT = 8

# Free/automated CAs dominate phishing infrastructure simply because they cost
# nothing and issue in seconds. Not damning on its own - most of the legitimate
# web uses them too - but it is context worth having next to certificate age.
FREE_CAS = ("let's encrypt", "zerossl", "buypass", "google trust services")


def _name_attribute(name: x509.Name, oid) -> str | None:
    attributes = name.get_attributes_for_oid(oid)
    return attributes[0].value if attributes else None


def _verification_state(domain: str) -> tuple[bool, str | None]:
    """Does this certificate actually validate for this hostname?"""
    context = ssl.create_default_context()
    try:
        with socket.create_connection((domain, 443), timeout=TLS_TIMEOUT) as raw:
            with context.wrap_socket(raw, server_hostname=domain):
                return True, None
    except ssl.SSLCertVerificationError as exc:
        return False, getattr(exc, "verify_message", None) or str(exc)
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


@beta_tool
def inspect_certificate(domain: str) -> str:
    """Inspect a domain's TLS certificate: who issued it, when, and what else it covers.

    Free and unmetered - run it on any domain that resolves, alongside
    check_registration and read_website.

    Args:
        domain: Bare domain to inspect, e.g. "paypa1-secure.com".
    Returns:
        JSON with: certificate_valid and why not if invalid, issuer_org,
        issued_by_free_ca, issued_on, certificate_age_days, expires_on,
        subject_common_name, san_domains and san_count.

        Read certificate_age_days against certificate_lifetime_days rather than
        on its own. Most DV certificates run 90 days and renew automatically,
        so a days-old certificate on a 90-day lifetime is routine rotation and
        means nothing. It is only interesting when it is out of keeping with
        the rest of the picture - a supposedly long-established storefront
        whose certificate history does not match its registration age.

        san_domains is the field to watch: it lists every other hostname on the
        same certificate. If several lookalikes of the brand appear there, you
        have found the rest of the campaign rather than just this one domain.
    """
    domain = normalize_domain(domain)
    if not domain:
        return problem("error", "no domain supplied")

    # Fetch without verification first: an expired, self-signed, or
    # wrong-hostname certificate is precisely what we want to read, and a
    # verifying fetch would refuse to hand it over.
    try:
        pem = ssl.get_server_certificate((domain, 443), timeout=TLS_TIMEOUT)
    except (socket.timeout, TimeoutError):
        return problem("error", "timed out connecting on port 443", domain=domain)
    except (socket.gaierror, ConnectionError, OSError) as exc:
        return problem(
            "error",
            f"could not establish a TLS connection: {type(exc).__name__}: {exc}",
            domain=domain,
            note="No HTTPS listener is not itself suspicious, but a brand storefront without one is unusual.",
        )

    try:
        certificate = x509.load_pem_x509_certificate(pem.encode())
    except ValueError as exc:
        return problem("error", f"could not parse the certificate: {exc}", domain=domain)

    try:
        san = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        san_domains = san.value.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        san_domains = []

    issued_on = certificate.not_valid_before_utc
    expires_on = certificate.not_valid_after_utc
    now = dt.datetime.now(dt.timezone.utc)

    issuer_org = _name_attribute(certificate.issuer, NameOID.ORGANIZATION_NAME)
    issuer_cn = _name_attribute(certificate.issuer, NameOID.COMMON_NAME)
    issuer_label = (issuer_org or issuer_cn or "").lower()

    valid, verification_error = _verification_state(domain)

    return ok(
        domain=domain,
        certificate_valid=valid,
        verification_error=verification_error,
        issuer_org=issuer_org,
        issuer_common_name=issuer_cn,
        issued_by_free_ca=any(ca in issuer_label for ca in FREE_CAS),
        subject_common_name=_name_attribute(certificate.subject, NameOID.COMMON_NAME),
        issued_on=issued_on.isoformat(),
        certificate_age_days=(now - issued_on).days,
        # Read age against lifetime, not on its own: most DV certificates run
        # 90 days and rotate automatically, so a days-old certificate on a
        # 90-day lifetime is routine renewal rather than new infrastructure.
        certificate_lifetime_days=(expires_on - issued_on).days,
        expires_on=expires_on.isoformat(),
        expired=expires_on < now,
        san_count=len(san_domains),
        # Bounded: wildcard/CDN certificates can legitimately carry hundreds.
        san_domains=san_domains[:40],
    )
