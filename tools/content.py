"""Website content inspection, at two deliberately different costs.

read_website is a direct HTTP fetch: free, unmetered, safe to run on anything
that resolves. analyze_content drives urlscan.io, which renders the page in a
real browser but draws on a limited free-tier daily quota. Keeping them as
separate tools is what gives the agent a real decision to make per candidate
instead of a fixed pipeline to walk.
"""

import difflib
import hashlib
import time
from urllib.parse import urljoin, urlparse

import requests
import urllib3
from anthropic import beta_tool
from bs4 import BeautifulSoup

from ._common import API_USER_AGENT, HTTP_TIMEOUT, api_key, normalize_domain, ok, problem

# Phishing kits routinely cloak: benign content to anything that looks like a
# scanner, the real lookalike page to anything that looks like a victim. To
# judge whether a site impersonates the brand we need the page as a visitor
# would receive it, so we present a browser user agent here.
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)

# Hostile infrastructure often has a broken or self-signed certificate, which
# is itself worth recording. We retry without verification and report
# tls_valid=False rather than giving up - safe here because we only ever read
# the response; we never send credentials or act on the content.
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

MAX_BODY_BYTES = 512_000

URLSCAN_SUBMIT = "https://urlscan.io/api/v1/scan/"
URLSCAN_RESULT = "https://urlscan.io/api/v1/result/{uuid}/"
URLSCAN_POLL_SECONDS = 5
URLSCAN_MAX_WAIT = 60


def _fetch(url: str, verify: bool):
    response = requests.get(
        url,
        headers={"User-Agent": BROWSER_UA},
        timeout=HTTP_TIMEOUT,
        allow_redirects=True,
        stream=True,
        verify=verify,
    )
    # Bounded read - a candidate domain can serve an arbitrarily large body.
    raw = response.raw.read(MAX_BODY_BYTES, decode_content=True) or b""
    response.close()
    return response, raw.decode(response.encoding or "utf-8", errors="replace")


@beta_tool
def read_website(domain: str) -> str:
    """Fetch a domain's homepage and summarise what a visitor would actually see.

    Free and unmetered - run this on any domain that resolves, before
    considering the quota-limited analyze_content.

    Args:
        domain: Bare domain to fetch, e.g. "paypa1-secure.com".
    Returns:
        JSON with: reachable, final_url, redirected_off_domain, http_status,
        tls_valid, title, meta_description, has_password_field, form_count,
        and a sample of external link hosts.

        Two fields carry most of the weight. has_password_field means the page
        collects credentials, the clearest sign of a live phishing page.
        redirected_off_domain distinguishes a lookalike that forwards to the
        real brand site (often defensive registration or affiliate abuse) from
        one hosting its own copy of the brand's pages.
    """
    domain = normalize_domain(domain)
    if not domain:
        return problem("error", "no domain supplied")

    last_error = None
    for scheme, verify in (("https", True), ("https", False), ("http", True)):
        try:
            response, body = _fetch(f"{scheme}://{domain}", verify)
        except requests.exceptions.SSLError as exc:
            last_error = f"TLS error: {exc}"
            continue
        except requests.RequestException as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            continue

        soup = BeautifulSoup(body, "html.parser")
        title = soup.title.string.strip() if soup.title and soup.title.string else None

        description = None
        meta = soup.find("meta", attrs={"name": "description"})
        if meta and meta.get("content"):
            description = meta["content"].strip()[:300]

        final_url = response.url
        final_host = normalize_domain(urlparse(final_url).netloc)

        external_hosts: list[str] = []
        for anchor in soup.find_all("a", href=True):
            host = normalize_domain(urlparse(urljoin(final_url, anchor["href"])).netloc)
            if host and host != final_host and host not in external_hosts:
                external_hosts.append(host)
            if len(external_hosts) >= 10:
                break

        return ok(
            domain=domain,
            reachable=True,
            scheme_used=scheme,
            tls_valid=(scheme == "https" and verify),
            http_status=response.status_code,
            final_url=final_url,
            redirected_off_domain=(final_host != domain),
            title=title,
            meta_description=description,
            has_password_field=bool(soup.find("input", attrs={"type": "password"})),
            form_count=len(soup.find_all("form")),
            external_link_hosts=external_hosts,
        )

    return ok(
        domain=domain,
        reachable=False,
        reason=last_error,
        note="Unreachable is not the same as harmless - a dormant lookalike can be activated later.",
    )


def _favicon_url(base_url: str, soup: BeautifulSoup) -> str:
    for link in soup.find_all("link", href=True):
        if "icon" in " ".join(link.get("rel") or []).lower():
            return urljoin(base_url, link["href"])
    return urljoin(base_url, "/favicon.ico")


def _favicon_digest(url: str) -> str | None:
    try:
        response = requests.get(
            url, headers={"User-Agent": BROWSER_UA}, timeout=HTTP_TIMEOUT, verify=False
        )
    except requests.RequestException:
        return None
    if response.status_code != 200 or not response.content:
        return None
    return hashlib.sha256(response.content[:200_000]).hexdigest()[:16]


def _page_profile(domain: str) -> dict | None:
    """Fetch one site and pull out just the fields worth comparing."""
    for scheme, verify in (("https", True), ("https", False), ("http", True)):
        try:
            response, body = _fetch(f"{scheme}://{domain}", verify)
        except requests.RequestException:
            continue
        soup = BeautifulSoup(body, "html.parser")
        return {
            "title": (soup.title.string or "").strip() if soup.title else "",
            "text": soup.get_text(" ", strip=True).lower()[:20000],
            "favicon": _favicon_digest(_favicon_url(response.url, soup)),
            "links": {
                normalize_domain(urlparse(urljoin(response.url, anchor["href"])).netloc)
                for anchor in soup.find_all("a", href=True)
            },
        }
    return None


@beta_tool
def compare_to_brand(candidate: str, brand: str) -> str:
    """Compare a candidate's homepage directly against the real brand's homepage.

    Free and unmetered. This is the only tool that looks at the legitimate
    brand site, so it is what turns "this domain looks odd" into "this domain
    is copying that specific brand".

    Args:
        candidate: The suspect domain, e.g. "paypa1-secure.com".
        brand: The legitimate brand domain it may be imitating, e.g. "paypal.com".
    Returns:
        JSON with favicon_match, title_similarity (0-1), candidate_mentions_brand,
        candidate_links_to_brand, and both page titles.

        favicon_match is the strongest single signal available here. Serving the
        brand's exact favicon is not something a coincidentally similarly-named
        business does, and phishing kits copy it by default because it renders
        in the browser tab. A favicon match alongside a credential form is close
        to conclusive. Conversely, two unrelated companies sharing a word in
        their name is not impersonation - weigh copied assets, not shared words.
    """
    candidate = normalize_domain(candidate)
    brand = normalize_domain(brand)
    if not candidate or not brand:
        return problem("error", "both a candidate and a brand domain are required")

    candidate_profile = _page_profile(candidate)
    if candidate_profile is None:
        return ok(
            candidate=candidate,
            brand=brand,
            candidate_reachable=False,
            note="The candidate served no page, so there was nothing to compare.",
        )

    brand_profile = _page_profile(brand)
    if brand_profile is None:
        return ok(
            candidate=candidate,
            brand=brand,
            candidate_reachable=True,
            brand_reachable=False,
            candidate_title=candidate_profile["title"],
            note="The brand site could not be fetched, so no comparison was possible.",
        )

    similarity = difflib.SequenceMatcher(
        None, candidate_profile["title"].lower(), brand_profile["title"].lower()
    ).ratio()

    return ok(
        candidate=candidate,
        brand=brand,
        candidate_reachable=True,
        brand_reachable=True,
        favicon_match=(
            candidate_profile["favicon"] is not None
            and candidate_profile["favicon"] == brand_profile["favicon"]
        ),
        candidate_favicon=candidate_profile["favicon"],
        brand_favicon=brand_profile["favicon"],
        title_similarity=round(similarity, 2),
        candidate_title=candidate_profile["title"],
        brand_title=brand_profile["title"],
        candidate_mentions_brand=brand.split(".")[0] in candidate_profile["text"],
        candidate_links_to_brand=brand in candidate_profile["links"],
    )


def _summarize_scan(data: dict, domain: str, uuid: str) -> str:
    page = data.get("page") or {}
    task = data.get("task") or {}
    verdict = (data.get("verdicts") or {}).get("overall") or {}
    lists = data.get("lists") or {}
    return ok(
        domain=domain,
        scan_uuid=uuid,
        page_title=page.get("title"),
        page_domain=page.get("domain"),
        page_ip=page.get("ip"),
        page_server=page.get("server"),
        page_asn=page.get("asnname"),
        screenshot_url=task.get("screenshotURL"),
        report_url=task.get("reportURL"),
        urlscan_malicious=verdict.get("malicious"),
        urlscan_score=verdict.get("score"),
        contacted_domains=len(lists.get("domains") or []),
    )


@beta_tool
def analyze_content(domain: str) -> str:
    """Run a full browser-rendered scan of a domain through urlscan.io.

    This is the expensive tool: it drives a real browser, takes 15-45 seconds,
    and consumes a limited free-tier daily quota. Reserve it for candidates the
    free tools already made suspicious. Never call it on a domain that failed
    to resolve, and do not call it on every candidate.

    Args:
        domain: Bare domain to scan, e.g. "paypa1-secure.com".
    Returns:
        JSON with the page as actually rendered (title, server, IP, hosting
        ASN), a screenshot_url a human reviewer can open, urlscan's own verdict
        score, and how many third-party domains the page contacted.
    """
    domain = normalize_domain(domain)
    if not domain:
        return problem("error", "no domain supplied")

    key = api_key("URLSCAN_API_KEY")
    if not key:
        return problem(
            "unavailable",
            "URLSCAN_API_KEY is not set - rely on read_website and say so in your evidence",
        )

    headers = {
        "API-Key": key,
        "Content-Type": "application/json",
        "User-Agent": API_USER_AGENT,
    }

    try:
        submission = requests.post(
            URLSCAN_SUBMIT,
            headers=headers,
            json={"url": f"http://{domain}", "visibility": "unlisted"},
            timeout=HTTP_TIMEOUT,
        )
    except requests.RequestException as exc:
        return problem("error", f"submission failed: {exc}")

    if submission.status_code == 429:
        return problem("rate_limited", "urlscan.io quota exhausted - rely on read_website instead")
    if submission.status_code == 401:
        return problem("unavailable", "urlscan.io rejected the API key")
    if submission.status_code not in (200, 201):
        return problem(
            "error",
            f"urlscan.io returned HTTP {submission.status_code}",
            detail=submission.text[:300],
        )

    try:
        uuid = (submission.json() or {}).get("uuid")
    except ValueError:
        return problem("error", "urlscan.io returned non-JSON on submission")
    if not uuid:
        return problem("error", "urlscan.io accepted the scan but returned no scan id")

    # The scan is asynchronous: the result endpoint 404s until it is ready.
    deadline = time.monotonic() + URLSCAN_MAX_WAIT
    while time.monotonic() < deadline:
        time.sleep(URLSCAN_POLL_SECONDS)
        try:
            result = requests.get(
                URLSCAN_RESULT.format(uuid=uuid),
                headers={"User-Agent": API_USER_AGENT},
                timeout=HTTP_TIMEOUT,
            )
        except requests.RequestException as exc:
            return problem("error", f"result fetch failed: {exc}", scan_uuid=uuid)

        if result.status_code == 200:
            try:
                return _summarize_scan(result.json(), domain, uuid)
            except ValueError:
                return problem("error", "urlscan.io returned non-JSON result", scan_uuid=uuid)
        if result.status_code != 404:
            return problem(
                "error", f"result fetch returned HTTP {result.status_code}", scan_uuid=uuid
            )

    return problem(
        "error",
        f"scan did not finish within {URLSCAN_MAX_WAIT}s",
        scan_uuid=uuid,
        report_url=f"https://urlscan.io/result/{uuid}/",
    )
