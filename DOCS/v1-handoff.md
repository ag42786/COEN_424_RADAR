# v1 Handoff: building the deterministic triage Lambda

**Status update: v1 is implemented and deployed.** Jon wrote the engine (`baseline.py`), and
[`v1/lambda_function.py`](../v1/lambda_function.py) now wraps it exactly as v2's handler wraps the agent. It
is live as `coen424-triage-v1-agent` and verified (HTTP 200, no version leak, rows stored as `v1`,
metrics emitted). This document is kept as the **reference for the contract v1 must keep**
(sections 3 and 4) if the rules change; the "placeholder" wording below describes the state it was
written in.

For Jon. Everything around v1 is built and live; what is left is the logic inside
[`v1/lambda_function.py`](../v1/lambda_function.py), which is a placeholder returning a fixed answer.
Read this top to bottom once, then use sections 3 and 8 as a checklist.

---

## 1. The job in one paragraph

The project runs two versions of one service behind the same `POST /triage` API: **v1** (a fixed,
rule-based microservice, yours) and **v2** (an AI agent that decides which checks to run, already
live). An API Gateway canary will shift traffic from v1 to v2 in steps and roll back if v2 misbehaves.
v1 is the baseline everything is compared against, so it must be **boring, deterministic and
correct**: same lookups, same fixed rules, same answer every run, no model calls.

## 2. Where things stand

| Piece | State |
| --- | --- |
| v2 (AI agent) | Live as `coen424-triage-v2-agent`, serving the real API |
| v1 | **Placeholder deployed** as `coen424-triage-v1-agent` (fixed `medium` answer). Your logic replaces it |
| Real API | `coen424-triage-api` (id `p8mtldhz88`, stage `prod`) now resolves its Lambda through a stage variable, so v1 can be switched in with no client change. Still serving v2 |
| Metrics | Both functions emit per-version CloudWatch metrics (`metrics.py`); dashboard `coen424-canary` |
| v1 IAM role | Own role `coen424-triage-v1-agent-role-mlq6qz4y`: CloudWatch Logs, SSM `/coen424/*` + decrypt, DynamoDB `coen424-triage-runs` (Put/Get/Query) |
| v1 settings | Python 3.13, x86_64, 120 s timeout, 512 MB, tags `project=coen424`, `version=v1` |
| Canary criteria | Draft in [canary-criteria.md](canary-criteria.md), numbers provisional |

## 3. The contract v1 must keep

The canary only works if a client **cannot tell which version answered**. Tests enforce most of
this (`tests/test_lambda_v1.py`) and must stay green.

**Request:** `{"domain": "...", "brand": "..."}`, direct or wrapped by API Gateway. Missing, non-string
or blank values return **400** with the same error body as v2 (the placeholder already does this;
keep it). OPTIONS returns 200.

**200 response keys, exactly these** (same as v2):
`run_id, domain, brand, risk_tier, confidence, recommended_action, summary, evidence, tools_called,
duration_ms, input_tokens, output_tokens, error, report_markdown`

| Field | Rule |
| --- | --- |
| `risk_tier` | `critical` / `high` / `medium` / `low` / `benign` |
| `confidence` | `high` / `medium` / `low` |
| `recommended_action` | `takedown_request` / `escalate_to_analyst` / `monitor` / `no_action` |
| `summary` | 2-3 sentences an analyst could act on |
| `evidence` | non-empty list of **strings**, each stating a finding **and why it matters**, each traceable to a tool result |
| `tools_called` | names of the lookups you ran, in order |
| `input_tokens`, `output_tokens` | `0` (no model) |
| `error` | `null` on success |
| `report_markdown` | the full report (see §4) |

**Never reveal the version.** No `version` field, and `run_id` must be
`storage.public_run_id(run_id)` (it strips the `#v1` suffix from the stored key). No "v1", "v2",
"model" or "agent produced by" text in the response or report. The version lives only in the
DynamoDB record.

**Headers:** copy `_response()` from the placeholder (CORS and `Cache-Control: no-store`); the
contract test compares them with v2's.

## 4. How to build it

### Reuse the existing lookups
`tools/` already has the lookups v2 uses. Each is wrapped by `@beta_tool`; call the plain function
through **`.func`**, which skips the model entirely:

```python
import json
from tools import check_registration, read_website, inspect_certificate, compare_to_brand

reg = json.loads(check_registration.func("example-login.com"))      # returns a JSON string
site = json.loads(read_website.func("example-login.com"))
cert = json.loads(inspect_certificate.func("example-login.com"))
cmp_ = json.loads(compare_to_brand.func("example-login.com", "example.com"))
```

Every tool returns a JSON string with a `"status"`: `ok`, `unavailable`, `rate_limited` or `error`.
**Handle all four.** Tools never raise, so a missing signal arrives as a status, not an exception.
When a signal is missing, lower `confidence` rather than guessing.

| Tool | Cost | Useful fields |
| --- | --- | --- |
| `check_registration(domain)` | free | `resolves`, `age_days`, `has_mx`, `nameservers`, `registrar` |
| `read_website(domain)` | free | `reachable`, `has_password_field`, `redirected_off_domain`, `title`, `form_count`, `external_link_hosts` |
| `inspect_certificate(domain)` | free | `certificate_valid`, `certificate_age_days`, `certificate_lifetime_days`, `san_domains`, `issued_by_free_ca` |
| `compare_to_brand(candidate, brand)` | free | `favicon_match` (strongest), `title_similarity` (0-1), `candidate_links_to_brand`, `candidate_mentions_brand` |
| `check_ip_reputation(domain)` | free tier, rate limited | `hosting_org`, `asn`, `country` |
| `check_domain_reputation(domain)` | **VirusTotal, about 4/min and 500/day** | `malicious_vendors`, `flagged_vendors`, `has_popularity_rank` |
| `analyze_content(domain)` | urlscan.io, needs a key we do not have | skip it in v1 |

### The rules are yours to design, but design them with these in mind
- **Fixed means fixed.** Same inputs, same tier, no randomness, no model.
- **v2 is graded against v1.** Criterion 3b: v2's tier must be within **one tier** of yours in at least
  80% of cases, and 3+ tiers apart in at most 5%. So sensible, defensible tiers matter more than clever
  ones. Tier order: `benign < low < medium < high < critical`.
- **Judgement v2 applies that you may want a rule for:** a freshly registered domain (young
  `age_days`) with a password form and no vendor flags is *more* urgent than a long-flagged one; a
  copied favicon is strong evidence while a shared word is weak; a domain that does not resolve is
  not the same as harmless; a redirect to the real brand is a different problem from hosting a copy of it.
- **Rate limits:** VirusTotal will not survive a load test if you call it for every request. Call the
  free tools always and VirusTotal only when the free signals already look risky. A shared lookup
  cache is planned (Alex) but not built yet.

A starting sketch, to adjust rather than adopt:

| Condition | Tier | Action |
| --- | --- | --- |
| Does not resolve | `low` | `monitor` |
| Resolves, no password field, no brand copying | `low` | `monitor` |
| Resolves + password field + favicon match or title similarity high + not just a redirect | `critical` | `takedown_request` |
| Resolves + one strong copying signal or a young domain + password field | `high` | `escalate_to_analyst` |
| Redirects to the real brand site | `medium` | `monitor` |

### Build the result and the report like v2 does
v2's `agent.triage_domain()` ends by returning a dict, and the handler stores and formats it. v1
should produce the **same dict shape** so `storage.save_run` and `report.render` work unchanged:

```python
verdict = {"risk_tier": ..., "confidence": ..., "recommended_action": ..., "summary": ..., "evidence": [...]}
trail = [{"name": "check_registration", "input": {"domain": candidate}}, ...]   # lookups you ran, in order
raw_results = [("check_registration", reg_json_string), ...]                     # what each returned
markdown = report.render(candidate, brand, verdict, trail, raw_results, error)

result = {
    "domain": candidate, "brand": brand, "version": "v1",      # version is stored, never returned
    "verdict": verdict, "trail": trail, "raw_results": raw_results, "markdown": markdown,
    "assessed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "duration_ms": ..., "input_tokens": 0, "output_tokens": 0, "error": None, "model": None,
}
run_id = storage.save_run(result)            # writes the DynamoDB row; returns "<time>#v1"
```
Normalise inputs with `normalize_domain` (in `tools`) first, as the agent does.

### Report and metrics
- **Metrics:** wrap the analysis like the v2 handler does: record **200** on success and **500** on
  failure with `metrics.record_request("v1", status, started, result)`. Do not record 400s or
  preflight. The docstring in the placeholder shows where.
- **Storage failure:** match v2 - return 500 with the report still included, and record a 500.
- **Wording:** `report.py` says "Tools the agent chose to call" in the trail section. That is fine for
  now; the contract is about structure, not identical prose.

## 5. Packaging

1. `v1/requirements.txt`: **uncomment the dependencies.** `tools/` imports `anthropic` just for the
   `@beta_tool` decorator, so it is needed even though v1 never calls the model.
2. `build_lambda.ps1`: in the `v1` entry, add `"report.py"` to `SharedFiles` and `"tools"` to
   `SharedDirs`, as the comment there says.
3. Keep the handler file named `lambda_function.py` with the function `lambda_handler`.

## 6. Test it

```powershell
python -m unittest discover -s tests -v      # contract tests must stay green
```
Add your own tests for the rules (feed fake tool outputs, assert the tier). The contract tests
(`test_lambda_v1.py`) already compare v1 and v2's keys, headers and error bodies, check that the
version does not leak, and check the metrics are recorded.

## 7. Deploy and check

```powershell
aws sso login --profile coen424-deploy
.\build_lambda.ps1 -Target v1 -Deploy                       # builds lambda-v1.zip and pushes it
.\invoke.ps1 paypa1-secure.com paypal.com -FunctionName coen424-triage-v1-agent
aws logs tail /aws/lambda/coen424-triage-v1-agent --since 5m --profile coen424-deploy
```
Then open the `coen424-canary` CloudWatch dashboard: v1's requests and latency appear in blue.
Do **not** touch the real API's stages or the stage variable; Alex runs the canary. A direct invoke
of v1 is safe and does not affect live traffic.

If you get `AccessDenied` from DynamoDB or SSM, tell Alex - it is a role-permission fix, not a code bug.

## 8. Done when

- [ ] Same 200 keys and 400 behaviour as v2, no version anywhere in the response or report
- [ ] Deterministic: the same domain gives the same tier twice
- [ ] Handles `unavailable` / `rate_limited` / `error` from every tool without raising
- [ ] Saves to DynamoDB with `version="v1"` and records metrics (200 and 500)
- [ ] All tests pass, including your rule tests
- [ ] Deployed, invoked directly against 3-4 domains (include one that does not resolve and one
      known lookalike), and the results look sensible
- [ ] Rules and tier thresholds written down so they can go in the report

## 9. Reference

- [canary-criteria.md](canary-criteria.md): how v1 and v2 will be judged
- [agent-design.md](agent-design.md): what v2 does and why, including the tool tiers and judgement rules
- The assignment PDF (`Project_Description-Fall2026_Updated.pdf`) is not in this repo; ask Alex for it. The
  relevant part is "Canary Release and Monitoring Criteria"

## 10. Questions worth settling with Alex

- Your tier mapping, because it drives the agreement metric (criterion 3b).
- Whether the latency and error thresholds in the criteria doc look right to you.
- AWS access: if you cannot run `aws sso login --profile coen424-deploy` against this account, Alex
  needs to add you to IAM Identity Center with the `Coen424Deploy` permission set, or deploy v1 for you.
