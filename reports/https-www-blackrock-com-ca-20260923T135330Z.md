# Domain triage: `https://www.blackrock.com/ca`

| Field | Value |
| --- | --- |
| Candidate | `https://www.blackrock.com/ca` |
| Brand | `https://www.blackstone.com/` |
| Risk tier | **BENIGN** |
| Confidence | high |
| Recommended action | `no_action` |
| Generated (UTC) | 2026-09-23T13:53:30Z |
| Produced by | `claude-sonnet-5` (v2, AI agent) |

## Summary

blackrock.com is the legitimate, long-standing website of BlackRock, Inc., a distinct global asset manager unrelated to Blackstone. The name similarity is coincidental (two real, well-known financial firms with similar-sounding names), not evidence of impersonation - no assets, content, or infrastructure are copied from Blackstone.

## Evidence

- Domain registered since 1997-11-26 (age_days: 10528), registrar CSC Corporate Domains (a corporate-focused registrar used by many large enterprises), with corporate nameservers ns1-6.blackrock.com.
- Valid TLS certificate issued by DigiCert (not a free/low-trust CA), covering www.blackrock.com and blackrock.com, well within normal 90-198 day lifetime and not suspiciously new.
- Homepage serves BlackRock's own legitimate investment management content with title 'Financial Planning & Investment Management | BlackRock' and no password field or credential-harvesting form (form_count: 1, has_password_field: false).
- compare_to_brand shows favicon_match: false (different favicon hashes), low title_similarity (0.32), candidate_mentions_brand: false, and candidate_links_to_brand: false - no copied assets or references to Blackstone.
- External links point to BlackRock's own subdomains and official social media (blackrock.com.cn, careers.blackrock.com, ir.blackrock.com, linkedin.com, etc.), consistent with a genuine corporate site rather than a lookalike.

## Investigation trail

Tools the agent chose to call, in order:

1. `check_registration({"domain": "blackrock.com"})`
2. `read_website({"domain": "blackrock.com"})`
3. `inspect_certificate({"domain": "blackrock.com"})`
4. `compare_to_brand({"brand": "blackstone.com", "candidate": "blackrock.com"})`
5. `submit_verdict(...)` — recorded the verdict above

## Raw tool output

What the tools actually returned, for checking the evidence above against the underlying data.

<details>
<summary><code>check_registration</code></summary>

```json
{
  "status": "ok",
  "domain": "blackrock.com",
  "resolves": true,
  "resolution_issue": null,
  "ip_addresses": [
    "69.52.2.199",
    "69.52.13.199"
  ],
  "has_mx": true,
  "mail_servers": [
    "10 mxa-00162b01.gslb.pphosted.com",
    "10 mxb-00162b01.gslb.pphosted.com",
    "20 mx0a-00162b01.pphosted.com",
    "20 mx0b-00162b01.pphosted.com"
  ],
  "nameservers": [
    "ns1.blackrock.com",
    "ns2.blackrock.com",
    "ns3.blackrock.com",
    "ns4.blackrock.com",
    "ns5.blackrock.com",
    "ns6.blackrock.com"
  ],
  "rdap_status": "ok",
  "registrar": "CSC Corporate Domains, Inc.",
  "registered_on": "1997-11-26T05:00:00Z",
  "age_days": 10528,
  "last_changed": "2025-11-21T06:04:52Z",
  "expires_on": "2026-11-25T05:00:00Z"
}
```

</details>

<details>
<summary><code>read_website</code></summary>

```json
{
  "status": "ok",
  "domain": "blackrock.com",
  "reachable": true,
  "scheme_used": "https",
  "tls_valid": true,
  "http_status": 200,
  "final_url": "https://www.blackrock.com/ca",
  "redirected_off_domain": false,
  "title": "Financial Planning & Investment Management | BlackRock",
  "meta_description": "BlackRock is a fiduciary that offers the world\u2019s largest institutional investors timely insights and access to deep global investment capabilities.",
  "has_password_field": false,
  "form_count": 1,
  "external_link_hosts": [
    "blackrock.com.cn",
    "careers.blackrock.com",
    "facebook.com",
    "x.com",
    "linkedin.com",
    "youtube.com",
    "ir.blackrock.com"
  ]
}
```

</details>

<details>
<summary><code>inspect_certificate</code></summary>

```json
{
  "status": "ok",
  "domain": "blackrock.com",
  "certificate_valid": true,
  "verification_error": null,
  "issuer_org": "DigiCert Inc",
  "issuer_common_name": "DigiCert Global G2 TLS RSA SHA256 2020 CA1",
  "issued_by_free_ca": false,
  "subject_common_name": "www.blackrock.com",
  "issued_on": "2026-05-27T00:00:00+00:00",
  "certificate_age_days": 119,
  "certificate_lifetime_days": 198,
  "expires_on": "2026-12-11T23:59:59+00:00",
  "expired": false,
  "san_count": 2,
  "san_domains": [
    "www.blackrock.com",
    "blackrock.com"
  ]
}
```

</details>

<details>
<summary><code>compare_to_brand</code></summary>

```json
{
  "status": "ok",
  "candidate": "blackrock.com",
  "brand": "blackstone.com",
  "candidate_reachable": true,
  "brand_reachable": true,
  "favicon_match": false,
  "candidate_favicon": "aad3adcfdc5cf919",
  "brand_favicon": "9dbd46dd5579a228",
  "title_similarity": 0.32,
  "candidate_title": "Financial Planning & Investment Management | BlackRock",
  "brand_title": "Blackstone - The World's Largest Alternative Asset Manager",
  "candidate_mentions_brand": false,
  "candidate_links_to_brand": false
}
```

</details>

<details>
<summary><code>submit_verdict</code></summary>

```json
{
  "status": "ok",
  "verdict_recorded": true,
  "domain": "blackrock.com",
  "risk_tier": "benign",
  "confidence": "high",
  "recommended_action": "no_action",
  "summary": "blackrock.com is the legitimate, long-standing website of BlackRock, Inc., a distinct global asset manager unrelated to Blackstone. The name similarity is coincidental (two real, well-known financial firms with similar-sounding names), not evidence of impersonation - no assets, content, or infrastructure are copied from Blackstone.",
  "evidence": [
    "Domain registered since 1997-11-26 (age_days: 10528), registrar CSC Corporate Domains (a corporate-focused registrar used by many large enterprises), with corporate nameservers ns1-6.blackrock.com.",
    "Valid TLS certificate issued by DigiCert (not a free/low-trust CA), covering www.blackrock.com and blackrock.com, well within normal 90-198 day lifetime and not suspiciously new.",
    "Homepage serves BlackRock's own legitimate investment management content with title 'Financial Planning & Investment Management | BlackRock' and no password field or credential-harvesting form (form_count: 1, has_password_field: false).",
    "compare_to_brand shows favicon_match: false (different favicon hashes), low title_similarity (0.32), candidate_mentions_brand: false, and candidate_links_to_brand: false - no copied assets or references to Blackstone.",
    "External links point to BlackRock's own subdomains and official social media (blackrock.com.cn, careers.blackrock.com, ir.blackrock.com, linkedin.com, etc.), consistent with a genuine corporate site rather than a lookalike."
  ],
  "assessed_at": "2026-09-23T13:53:27.350942+00:00"
}
```

</details>

---

_Generated by `agent.py` — COEN 424 project._
