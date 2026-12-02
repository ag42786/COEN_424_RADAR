# Canary Release: Criteria and Results (v1 → v2)

**Service:** brand-impersonation domain triage, `POST /triage` on API Gateway (`coen424-triage-api`, stage `prod`)
**v1:** deterministic microservice (`coen424-triage-v1-agent`, fixed lookups and rules, no model)
**v2:** AI agent (`coen424-triage-v2-agent`, Claude chooses the lookups and writes the verdict)
**Demonstrated:** 2026-12-02. Thresholds below are the initial values and are open to tuning.

The facade is the API Gateway `prod` stage. A stage variable names the Lambda that answers, and a
canary setting sends a chosen share of requests to the other version. Both versions return the same
response shape and neither reveals its version, so a client cannot tell which one answered.

---

## 1. Criteria table (defined before the canary)

| # | Metric | How it is measured | Threshold | Action when violated |
| --- | --- | --- | --- | --- |
| 1 | **Availability**: v2 failure rate | HTTP 5xx and timeouts ÷ v2 requests, from per-version CloudWatch metrics emitted by each handler | ≤ 5% | Roll back to v1 |
| 2 | **Latency**: v2 p95 | 95th percentile of v2 handler time over the step window (v1 shown beside it) | ≤ 45 s | Roll back to v1 |
| 3a | **Correctness**: valid responses | % of v2 results that have a recorded verdict, valid tier / confidence / action values, a non-empty evidence list and no error, and that match the stored DynamoDB row | ≥ 95% | Roll back to v1 |
| 3b | **Correctness**: agreement with v1 | For each domain, v2's risk tier compared with v1's (tiers ordered benign < low < medium < high < critical). % within one tier, and % three or more tiers apart | ≥ 80% within one tier; ≤ 5% three or more apart | Roll back; review every severe case by hand |
| 4 | **Cost**: v2 cost per request | (input tokens × input price + output tokens × output price) ÷ v2 requests, from stored token counts; v1 cost shown beside it | ≤ $0.10 per request, and mean tokens ≤ 12,000 in / 1,500 out | Roll back to v1 |
| 5 | **Credit precondition** | Prepaid Anthropic balance checked before each step | ≥ 1.5 × estimated cost of the remaining steps | Do not start or advance until topped up |

Every row applies at every step. **Any single violation rolls all traffic back to v1.**

## 2. How the canary ran

- **Traffic steps:** a share of requests is moved from v1 to v2 in steps; each change takes about
  **3 minutes** to take effect fully (measured: 100-130 s, easing in gradually), so the first 3 minutes
  after a change are excluded from judgement.
- **Load:** requests sent from a fixed pool of 13 domains (`canary/pool.json`), including decoy sites
  hosted in this project's own AWS account so that high-risk cases are tested without touching real
  phishing infrastructure. Each pool entry has an expected tier band set by what an analyst would
  conclude, independent of either version's output.
- **Monitoring:** CloudWatch dashboard `coen424-canary` (per-version requests, failure rate, p95 latency,
  tokens, estimated cost, with each rollback limit drawn as a line) plus API Gateway and Lambda
  cross-checks.

### What was demonstrated

| Step | What happened | Evidence |
| --- | --- | --- |
| Base set to v1 | All traffic answered by v1 (0 model tokens, about 1 s) | Response `input_tokens: 0` |
| **Canary step: 50% to v2** | Requests alternated between versions; the dashboard recorded **5 v1 and 5 v2 requests in one minute** (13:53 UTC) | Dashboard, responses |
| **Rollback** | Triggered by tightening a threshold below v2's observed value (the method the assignment suggests); traffic returned to v1 only | Responses back to `input_tokens: 0` |
| **Second step: 20% to v2** | Canary share set to 20% (80% remained on v1) before promotion | Stage settings, dashboard |
| **Promotion** | v2 made the base, canary removed; final state `base = v2`, no canary (deployment `cptopj`) | Stage status, responses with tokens > 0 |

## 3. Measured results

Window: the demo hour on 2026-12-02 (about 47 v1 and 25 v2 requests on the dashboard; 47 v1 and 32 v2
stored results for the day).

| # | Metric | Measured | Threshold | Result |
| --- | --- | --- | --- | --- |
| 1 | v2 failure rate | **0%** (0 failures; v1 also 0) | ≤ 5% | Pass |
| 2 | v2 p95 latency | **33.5 s** (v1: 14.7 s) | ≤ 45 s | Pass |
| 3a | Valid v2 results | **32 / 32 = 100%** | ≥ 95% | Pass |
| 3b | Within one tier of v1 | **29 / 30 = 96.7%** of requests; **9 / 10 = 90%** of distinct domains | ≥ 80% | Pass |
| 3b | Three or more tiers apart | **1 / 30 = 3.3%** of requests; 1 / 10 domains | ≤ 5% | Pass per request; the one case was reviewed (below) |
| 4 | v2 cost per request | **$0.047** (v1: negligible) | ≤ $0.10 | Pass; mean tokens under the ceilings |
| 5 | Credit precondition | Checked manually | ≥ 1.5 × estimate | Manual |

### Correctness: what the comparison showed

- **18 of the 30 compared requests were the same domain**, so the per-request percentages are
  inflated; the per-domain figures (9 of 10 within one tier, 4 of 10 identical) are the fairer reading.
- **The one severe disagreement** was the decoy site that redirects to the real brand. v2 rated it
  `benign`, v1 rated it `high` and recommended a takedown. The analyst's expected band is
  benign to low, so **v2 was right and v1 was wrong**. A redirect makes the candidate's page identical
  to the brand's, which trips v1's "copied favicon plus brand mention" rule. This is a v1 rule gap the
  pool was designed to find.
- **Against the analyst's expected bands** (pool domains only): v1 landed in band 21 of 22 times; v2
  7 of 10. v2's three misses were all in the cautious direction (two runs of the decoy "password form
  plus brand-like title" site rated `critical` instead of `high`, and one unrelated airline site rated
  `medium` instead of `low`). v2 never rated a threat below its band.
- **Reproduce:** `python canary/analyze_stored_runs.py` recomputes 3a and 3b from the stored results.

## 4. Why these thresholds

- **Availability ≤ 5%.** v2 depends on things outside our control (the model API, rate-limited lookups,
  the target site, a valid tool call). Loose enough to tolerate an upstream hiccup, tight enough that a bad
  deploy fails immediately. At small step sizes one failure can exceed 5%, which is intended: the first step
  is the cheapest place to find a problem.
- **p95 ≤ 45 s.** Observed v2 runs take 8-60 s depending on how many lookups the agent chooses. 45 s is
  about 2-3× the typical run and catches regressions such as the agent looping. It is not compared with v1's
  speed, because an agent that makes several lookups and a model call will always be slower than fixed rules;
  the question is whether it is fast enough to use.
- **Two correctness checks.** The assignment notes an agent can return a successful response that is wrong.
  3a catches unusable responses (a known intermittent issue is a malformed verdict call, hence 95% not 100%).
  3b compares the two versions on the same input; "within one tier" because v2 is meant to judge differently
  (for example ranking a fresh, unflagged lookalike above one many vendors already flag), and three tiers
  apart is the gap an analyst would act on.
- **Cost ≤ $0.10 and a token ceiling.** Observed runs are about 8-9k input and under 1.5k output tokens,
  roughly $0.04-$0.08. v2 will always cost more than v1; the criterion is an absolute cap plus a reported
  ratio, not "cheaper than v1".
- **Credit precondition.** Spend is bounded by prepaid credit, not by a budget, so the risk is the balance
  running out mid-step and producing errors that look like v2 failures. A pre-check prevents a false rollback.

## 5. Limitations and next steps

- **Small sample.** About 25 v2 requests in the dashboard window, mixed with earlier test traffic, and the
  step sizes (50% and 20%) were chosen for demonstration. A full run would use steps of 10%, 25% and 50%
  with a fixed measurement window each, using the runner (`canary/runner.py run-step`).
- **Thresholds are initial values** and should be tuned from a baseline run against the full pool.
- **Correctness (3a, 3b) was computed from stored results after the fact**, not live per step.
- **Token prices are assumed** ($3 / $15 per million tokens) and should be confirmed; every dollar figure
  depends on them.
- **Rollback was triggered by a tightened threshold**, as the assignment permits, not by a genuine failure.
- **Findings to act on:** v1 rates a redirect to the real brand as high (rule gap above); v2 occasionally
  makes retried verdict calls that inflate its token use (one observed run reached 18k input tokens).
- **Not built:** a shared cache for rate-limited lookups, which a longer load test would need.
