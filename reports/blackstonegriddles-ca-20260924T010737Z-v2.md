# Domain triage: `blackstonegriddles.ca`

| Field | Value |
| --- | --- |
| Candidate | `blackstonegriddles.ca` |
| Brand | `blackstone.com` |
| Risk tier | **BENIGN** |
| Confidence | high |
| Recommended action | `no_action` |
| Generated (UTC) | 2026-09-24T01:07:37Z |
| Produced by | `claude-sonnet-5` (v2, AI agent) |

## Summary

blackstonegriddles.ca is the Canadian storefront for Blackstone Products (outdoor griddle maker), not an impersonation of blackstone.com (which appears to be Blackstone Inc., the investment firm). The domain is long-registered (since 2017, ~3200 days), links out to the legitimate blackstoneproducts.com, has no password field, and shares no visual assets (favicon, title) with blackstone.com.

## Evidence

- Domain registered 2017-12-19, age 3200 days, registrar GoDaddy Canada - not freshly created infrastructure
- Valid TLS cert from Starfield (GoDaddy CA), issued 4 days ago but with normal 90-day lifetime consistent with routine renewal, not new setup
- Homepage title 'Home - Blackstone Griddles' with meta description referencing 'Blackstone Products Canada', and external links include the legitimate blackstoneproducts.com - indicating this is the real brand's Canadian site, not a lookalike
- No password field present (has_password_field: false), reducing credential-harvesting concern
- compare_to_brand shows favicon_match false and title_similarity only 0.19, but brand_title returned 'Just a moment...' (bot-check page), suggesting blackstone.com is an unrelated entity (likely Blackstone Inc. investment firm) rather than the griddle brand being copied
- candidate_links_to_brand is false - the site does not attempt to route traffic to blackstone.com, further indicating it is not impersonating that specific brand

## Investigation trail

Tools the agent chose to call, in order:

1. `check_registration({"domain": "blackstonegriddles.ca"})`
2. `read_website({"domain": "blackstonegriddles.ca"})`
3. `inspect_certificate({"domain": "blackstonegriddles.ca"})`
4. `compare_to_brand({"brand": "blackstone.com", "candidate": "blackstonegriddles.ca"})`
5. `submit_verdict(...)` — recorded the verdict above

## Raw tool output

What the tools actually returned, for checking the evidence above against the underlying data.

<details>
<summary><code>check_registration</code></summary>

```json
{
  "status": "ok",
  "domain": "blackstonegriddles.ca",
  "resolves": true,
  "resolution_issue": null,
  "ip_addresses": [
    "192.124.249.158"
  ],
  "has_mx": true,
  "mail_servers": [
    "10 blackstonegriddles-ca.p10.mxthunder.com",
    "30 blackstonegriddles-ca.p30.mxthunder.net",
    "20 blackstonegriddles-ca.p20.mxthunder.net",
    "40 blackstonegriddles-ca.p40.mxthunder.net"
  ],
  "nameservers": [
    "16.sucuridns.com",
    "10.sucuridns.com",
    "12.sucuridns.com",
    "19.sucuridns.com"
  ],
  "rdap_status": "ok",
  "registrar": "Go Daddy Domains Canada, Inc",
  "registered_on": "2017-12-19T15:58:45Z",
  "age_days": 3200,
  "last_changed": "2026-02-02T16:01:36Z",
  "expires_on": "2026-12-19T15:58:45Z"
}
```

</details>

<details>
<summary><code>read_website</code></summary>

```json
{
  "status": "ok",
  "domain": "blackstonegriddles.ca",
  "reachable": true,
  "scheme_used": "https",
  "tls_valid": true,
  "http_status": 200,
  "final_url": "https://blackstonegriddles.ca/",
  "redirected_off_domain": false,
  "title": "Home - Blackstone Griddles",
  "meta_description": "Blackstone Products Canada \u00b7 Created by Enthusiasts for Outdoor Cooking. Breakfast, Lunch, Dinner, and much more! Get Your Griddle Canada!",
  "has_password_field": false,
  "form_count": 4,
  "external_link_hosts": [
    "instagram.com",
    "youtube.com",
    "tiktok.com",
    "facebook.com",
    "blackstoneproducts.com",
    "cookiedatabase.org"
  ]
}
```

</details>

<details>
<summary><code>inspect_certificate</code></summary>

```json
{
  "status": "ok",
  "domain": "blackstonegriddles.ca",
  "certificate_valid": true,
  "verification_error": null,
  "issuer_org": "Starfield Technologies",
  "issuer_common_name": "Starfield TLS Intermediate CA DV - R1v1",
  "issued_by_free_ca": false,
  "subject_common_name": "blackstonegriddles.ca",
  "issued_on": "2026-09-19T21:03:53+00:00",
  "certificate_age_days": 4,
  "certificate_lifetime_days": 90,
  "expires_on": "2026-12-18T21:03:53+00:00",
  "expired": false,
  "san_count": 2,
  "san_domains": [
    "www.blackstonegriddles.ca",
    "blackstonegriddles.ca"
  ]
}
```

</details>

<details>
<summary><code>compare_to_brand</code></summary>

```json
{
  "status": "ok",
  "candidate": "blackstonegriddles.ca",
  "brand": "blackstone.com",
  "candidate_reachable": true,
  "brand_reachable": true,
  "favicon_match": false,
  "candidate_favicon": "38200e5c1346add9",
  "brand_favicon": null,
  "title_similarity": 0.19,
  "candidate_title": "Home - Blackstone Griddles",
  "brand_title": "Just a moment...",
  "candidate_mentions_brand": true,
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
  "domain": "blackstonegriddles.ca",
  "risk_tier": "benign",
  "confidence": "high",
  "recommended_action": "no_action",
  "summary": "blackstonegriddles.ca is the Canadian storefront for Blackstone Products (outdoor griddle maker), not an impersonation of blackstone.com (which appears to be Blackstone Inc., the investment firm). The domain is long-registered (since 2017, ~3200 days), links out to the legitimate blackstoneproducts.com, has no password field, and shares no visual assets (favicon, title) with blackstone.com.",
  "evidence": [
    "Domain registered 2017-12-19, age 3200 days, registrar GoDaddy Canada - not freshly created infrastructure",
    "Valid TLS cert from Starfield (GoDaddy CA), issued 4 days ago but with normal 90-day lifetime consistent with routine renewal, not new setup",
    "Homepage title 'Home - Blackstone Griddles' with meta description referencing 'Blackstone Products Canada', and external links include the legitimate blackstoneproducts.com - indicating this is the real brand's Canadian site, not a lookalike",
    "No password field present (has_password_field: false), reducing credential-harvesting concern",
    "compare_to_brand shows favicon_match false and title_similarity only 0.19, but brand_title returned 'Just a moment...' (bot-check page), suggesting blackstone.com is an unrelated entity (likely Blackstone Inc. investment firm) rather than the griddle brand being copied",
    "candidate_links_to_brand is false - the site does not attempt to route traffic to blackstone.com, further indicating it is not impersonating that specific brand"
  ],
  "assessed_at": "2026-09-24T01:07:32.768895+00:00"
}
```

</details>

---

_Generated by `agent.py` — COEN 424 project._
