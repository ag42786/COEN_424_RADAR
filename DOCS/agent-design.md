# The v2 Triage Agent — What It Does Today

A description of the agent as currently built and deployed, not as planned.
Where something is not implemented or not yet exercised, it says so.

---

## In one paragraph

The agent is given two domains: a **candidate** that may be impersonating a
brand, and the **legitimate brand domain** itself. It investigates the
candidate using a suite of seven investigative tools, decides for itself which
ones are worth calling, and finishes by recording a structured verdict — a
risk tier, a confidence level, a recommended action, and a list of evidence in
which every item must trace back to something a tool actually returned.

The distinguishing feature versus the deterministic v1 is not that it gathers
more data. It is that **the model chooses what to gather**, in what order, and
decides when the picture is clear enough to stop.

---

## The flow

```text
  candidate + brand domain
            │
            ▼
  ┌─────────────────────┐
  │  Claude Sonnet 5    │◄──────────────┐
  │  (captain agent)    │               │
  └─────────┬───────────┘               │
            │ decides which tool         │ result fed back
            ▼                            │
  ┌─────────────────────┐               │
  │  one of 7 tools     │───────────────┘
  └─────────────────────┘
            │
            │ loop until submit_verdict is called AND validates
            ▼
  ┌─────────────────────┐
  │  structured verdict │
  └─────────┬───────────┘
            │
      ┌─────┴─────┐
      ▼           ▼
  markdown     DynamoDB
   report      (Lambda path)
```

The loop is capped at **12 iterations** so a confused run cannot spend
indefinitely — every turn is billed. Since the verdict-gating fix below, a
rejected `submit_verdict` call no longer ends the run early: the loop keeps
going so the model can retry, still bounded by the same cap.

---

## The tool suite

Tools are deliberately tiered by cost, and the model is told the tiers. This
is what gives it a real decision to make on each candidate rather than a fixed
checklist to walk.

| Tool | Cost | Status | What it answers |
| --- | --- | --- | --- |
| `check_registration` | Free | ✅ active | Is it registered, how old, can it send mail |
| `read_website` | Free | ✅ active | What does a visitor actually see |
| `inspect_certificate` | Free | ✅ active | Who issued its TLS cert, when, what else it covers |
| `compare_to_brand` | Free | ✅ active | Is it copying the real brand's site |
| `check_ip_reputation` | Free (unauthenticated ipinfo.io tier) | ✅ active | What network is it hosted on |
| `check_domain_reputation` | Rate-limited (VirusTotal) | ✅ active | Has any security vendor flagged it |
| `analyze_content` | Daily quota (urlscan.io) | ⏸ unexercised — `URLSCAN_API_KEY` not set | Full browser render + screenshot |
| `submit_verdict` | — | ✅ active | Records the final assessment |

The instruction to the model is: run the four free tools on anything that
resolves, escalate to the rate-limited ones when the free signals are unclear
or already concerning, and reserve the browser scan for candidates that
already look like an active threat. A domain that does not resolve ends the
investigation immediately.

`check_ip_reputation` runs against ipinfo.io's unauthenticated tier — no
`IPINFO_TOKEN` is configured, and real report output (hosting org, ASN,
geolocation) confirms this tier is sufficient at the project's request volume.
A token would only matter if that rate limit started getting hit.

---

## How it analyses a website

Six tools contribute real analytical signal. Each answers a question the
others cannot.

### 1. Is anything actually there? — `check_registration`

Resolves **A**, **MX**, and **NS** records, then queries **RDAP** (the modern
replacement for WHOIS) for registration metadata.

| Signal | Why it matters |
| --- | --- |
| `age_days` | The strongest single signal. A lookalike registered days ago is typically staged for an imminent campaign and has not been reported anywhere yet. |
| `has_mx` | Mail is configured, so the domain can send phishing from a convincing address. |
| `nameservers` | Reveals infrastructure maturity — a business paying for managed DNS or a WAF behaves differently from a squatter. |
| `registrar` | Some registrars are disproportionately represented in abuse. |

**A subtlety handled explicitly:** RFC 7505 defines a "null MX" record (`0 .`)
meaning *this domain accepts no mail*. Read naively that looks like an MX
record exists, which would invert the signal. These are filtered out, so
`has_mx` means what it claims.

If DNS returns **NXDOMAIN**, the investigation stops there — nothing else can
be learned, and a verdict is recorded immediately.

### 2. What does a visitor see? — `read_website`

A direct HTTP fetch, with three deliberate design choices:

**It presents a browser user agent.** Phishing kits routinely *cloak*: they
serve benign content to anything that looks like a scanner and the real
lookalike page to anything that looks like a victim.

**It tolerates broken TLS.** The fetch is attempted three ways in order:

```text
https (certificate verified)  →  https (unverified)  →  http
```

Hostile infrastructure frequently has an expired or self-signed certificate,
which is itself worth recording rather than refusing to look.

**It reads a bounded number of bytes** (512 KB), since a candidate domain can
serve an arbitrarily large response.

From the retrieved page it extracts `has_password_field` (the clearest single
sign of a live phishing page), `redirected_off_domain` (distinguishes a
lookalike that forwards to the real brand — often defensive registration or
affiliate abuse — from one hosting its own copy of the brand's pages),
`title`, `meta_description`, `external_link_hosts`, and `form_count`.

### 3. When was it actually stood up? — `inspect_certificate`

Registration age can mislead — a domain registered years ago may have been
dormant and only recently re-provisioned. The certificate is fetched
**without verification**, deliberately, so expired, self-signed, and
hostname-mismatched certificates can still be read; a verifying fetch would
refuse to hand them over.

| Signal | Why it matters |
| --- | --- |
| `san_domains` | **The highest-value field here.** The Subject Alternative Name list shows every other hostname on the same certificate — if several lookalikes of the brand appear, you have found the rest of the campaign. |
| `certificate_age_days` vs `certificate_lifetime_days` | Must be read **together**. Most DV certificates run 90 days and rotate automatically, so a three-day-old certificate on a 90-day lifetime is routine renewal and means nothing on its own. |
| `certificate_valid` + `verification_error` | *Why* it fails is the signal — expired, self-signed, and wrong-hostname are different stories. |
| `issued_by_free_ca` | Free automated CAs dominate phishing simply because they're free and fast — context, not proof, since most of the legitimate web uses them too. |

### 4. Is it copying the brand? — `compare_to_brand`

The only tool that looks at the **legitimate brand site**, turning "this
domain looks odd" into "this domain is copying that specific brand." Fetches
both homepages and compares them.

| Signal | Weight |
| --- | --- |
| `favicon_match` | **Strongest.** SHA-256 hashed and compared directly. Serving the brand's exact favicon is not something a coincidentally similarly-named business does. |
| `title_similarity` | Ratio from 0 to 1 between the two page titles. |
| `candidate_links_to_brand` | Linking *to* the real brand suggests an affiliate or reseller, not an impersonator. |
| `candidate_mentions_brand` | **Weak on its own** — two unrelated businesses can share a word in their names. |

Governing principle, stated in the system prompt: **weigh copied assets over
shared words.** A shared word is weak evidence; a copied asset is strong
evidence.

### 5. What is it sitting on? — `check_ip_reputation` and `check_domain_reputation`

Two different questions:

- **`check_domain_reputation`** (VirusTotal) — *has anyone flagged this name?*
  "Not known to VirusTotal" is **informative, not reassuring**: a domain no
  vendor has catalogued is usually new rather than safe.

  Beyond the aggregate malicious/suspicious/harmless counts, the tool surfaces:
  - **`flagged_vendors`** — which *specific* vendors flagged something and
    what they called it (phishing vs malware vs spam). Vendors agreeing on the
    same label is stronger evidence than the same count spread across
    disagreeing labels, which usually means noise rather than a real finding.
  - **`has_popularity_rank` / `popularity_ranks`** — a real, independent
    legitimacy signal. Genuine brand sites are usually ranked by at least one
    of Majestic/Cisco Umbrella/Statvoo/Alexa; a phishing domain essentially
    never is, regardless of how old its registration looks. This is the field
    that let a real run correctly conclude a domain was "a longstanding
    low-traffic site rather than a freshly deployed lookalike."
  - **`community_votes`** and **`tags`** — VirusTotal's own community
    harmless/malicious votes and vendor-assigned categorization tags.

  One API call, all of the above from the same response — no extra rate-limit
  cost for the richer read.

- **`check_ip_reputation`** (DNS + ipinfo) — *what network is it on?* A
  lookalike hosted on a network with a long abuse history reads very
  differently from an identical one parked at a mainstream cloud provider.

---

## The judgement layer

Signal gathering is only half of it. The system prompt encodes reasoning
rules the tools cannot express:

**Recency outranks notoriety.** A domain registered days ago, serving a
credential form, that no vendor has flagged yet is usually *more* urgent than
one dozens of vendors already flag. The flagged one is known and already
being handled elsewhere; the fresh one is not.

**Certificate age means nothing without certificate lifetime.** Read together,
not in isolation — a days-old cert on a 90-day lifetime is routine rotation,
not new infrastructure.

**Unreachable is not innocent.** Dormant infrastructure registered to resemble
the brand is worth monitoring, not dismissing.

**Missing signals must be declared.** If a tool was unavailable or
rate-limited, the model is required to say so in its evidence and lower its
confidence rather than quietly presenting a thinner picture as complete.

**Every evidence item must cite a tool result, and must say why it matters,
not just what was found.** The evidence schema requires full clauses — "fact,
and why it's significant" — not clipped data points. This was a real
regression once (see Known Issues) and is now enforced explicitly in the
tool's schema description.

---

## Output

### The verdict

Produced through the `submit_verdict` tool rather than as free prose, so its
shape is guaranteed. Three fields are **schema-constrained enums** — the model
cannot return a value outside these sets:

| Field | Allowed values |
| --- | --- |
| `risk_tier` | `critical` · `high` · `medium` · `low` · `benign` |
| `confidence` | `high` · `medium` · `low` |
| `recommended_action` | `takedown_request` · `escalate_to_analyst` · `monitor` · `no_action` |

Plus a free-text `summary` and a list of `evidence` strings.

**The verdict data flows from the tool *call's arguments*, not from the tool's
return value.** `submit_verdict`'s own return payload is deliberately terse —
just a confirmation message telling the model the triage is complete and to
call nothing further. Echoing the full verdict back in the return value once
caused the model to keep working with it, re-recording the same verdict
repeatedly. `agent.py` reads the verdict from `block.input` (what the model
proposed) once that specific call is confirmed to have validated — see below.

### Verdict validation and retry

`@beta_tool` validates the model's arguments against `submit_verdict`'s schema
*before* the function body runs. A call that fails validation still produces a
normal-looking `tool_use` block — the failure only shows up in the
corresponding `tool_result`. `agent.py` handles this explicitly:

1. Every `submit_verdict` call is staged in `pending_verdicts`, keyed by its
   `tool_use_id` — not accepted yet.
2. Once the matching `tool_result` arrives, if it's an error the staged
   candidate is discarded and the loop continues, letting the model see its
   own mistake and retry.
3. Only a call confirmed to have validated is promoted to the final verdict,
   and only then does the loop break.

This exists because early versions accepted `block.input` the instant a call
was *proposed*, before knowing whether it would validate — silently storing
malformed data as if it were a real verdict.

---

### The markdown report

Rendered deterministically by `report.py` — the model never formats the
document, it only decides what goes in it. Contains a header table, the
summary and evidence, an **investigation trail** (which tools were called, in
order), and **raw tool output** in collapsed sections, so claimed evidence can
be checked against what the tools actually returned.

### The stored record

Two deployment paths, deliberately different:

- **Local CLI** (`python agent.py <candidate> <brand>`) writes the markdown to
  `reports/` and does **not** touch DynamoDB.
- **Lambda** (`v2/lambda_function.py`, behind API Gateway) calls
  `storage.save_run()` to write the full record — verdict fields promoted to
  top-level attributes, plus the rendered markdown, token counts, and
  duration — to the `coen424-triage-runs` DynamoDB table. It does not write
  local files; Lambda's filesystem is read-only outside `/tmp`.

The deployed Lambda is reachable over a public API Gateway REST endpoint
(`POST /triage`), with secrets sourced from SSM Parameter Store at cold start
rather than bundled in the deployment package. Infra details live in
`Notes/aws-setup-reference.md`, not here — this file stays scoped to what the
agent and its tools actually do.

---

## Known issues

**Intermittent malformed `submit_verdict` calls — not fully resolved.**
Observed multiple times, exclusively on domains with substantial real content
to synthesize (never on a domain that fails to resolve): the model
occasionally generates the old Claude XML tool-call syntax
(`<invoke name="..."><parameter name="...">...`) instead of a native JSON tool
call, and it leaks as literal text into a string field or causes a required
field to go missing entirely. Three distinct severities have been observed on
the same domain across different runs:

- Clean success, first try
- Rejected once, retried successfully
- Rejected on 8 consecutive attempts, exhausting the iteration budget with no
  verdict produced at all

The validate-then-discard-and-retry mechanism (above) correctly prevents
corrupted data from ever being accepted as a final verdict, but does **not**
guarantee the model recovers — the two back-to-back failures in the worst
observed case show it can repeat the identical broken pattern rather than
self-correct. This is a model-generation behavior, not a gap in the tool
schema or the docstrings, and remains open.

---

## What it deliberately does not do

- **Generate candidate domains.** It triages one domain it is given. Typosquat
  permutation is a separate, deterministic step, not yet built (this is v1's
  job).
- **Act on its verdict.** No blocking, no takedown submission. Output is a
  recommendation for a human.
- **Persist locally when deployed.** Local runs write files; the Lambda path
  writes to DynamoDB. Neither path does both.
