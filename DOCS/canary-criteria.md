# Canary Release Criteria (v1 → v2)

Status: **DRAFT for Alex and Jon to review.** Every number is provisional until the
baseline run in §1 has been done. Written before any traffic is shifted, as the
assignment requires.

The canary routes a growing share of `POST /triage` traffic from v1 (deterministic
microservice, `coen424-triage-v1-agent`) to v2 (AI agent, `coen424-triage-v2-agent`)
through the API Gateway `prod` stage. If any criterion in §2 is violated at a step,
**all traffic goes back to v1.**

---

## 1. How the canary runs

| Parameter | Value | Why |
| --- | --- | --- |
| Traffic steps | **10% → 25% → 50% → 100%** | Three canary steps before full promotion (assignment minimum); the 100% step is the promotion itself, verified for 5 min |
| Load per step | **10 requests/min**, same fixed pool of test domains every step | "Same load for a fixed duration" - and a fixed pool keeps external API quotas and cost predictable |
| Settle period | **3 min** at each step, **excluded** from metrics | Measured on the practice API: a stage change takes 100-130 s to fully apply, easing in gradually. Measuring earlier mixes the old and new split |
| Measurement window | **12 min** at each step (about 120 requests) | Gives roughly 12 / 30 / 60 v2 requests at 10% / 25% / 50% |
| Baseline (step 0) | ~30 requests with **all traffic on v1**, then ~30 on v2 alone, before the canary | v2's real latency and token use are only estimated today; the thresholds below are recalibrated from this run |
| Evaluation | At the end of each window, against §2 | One decision per step: promote to the next step, or roll back |

Rough v2 volume for the whole test: 12 + 30 + 60 + ~50 ≈ **150 v2 runs**. At the assumed token
prices that is roughly **$5-12**: about $0.035 for a typical run (7.8k in / 0.8k out) up to about
$0.08 for a run with rejected-verdict retries (18k in / 1.8k out). Confirm the real prices (see §3).

---

## 2. Criteria table

| # | Metric | How it is measured | Threshold | Action when violated |
| --- | --- | --- | --- | --- |
| 1 | **Availability** - v2 failure rate | `failures / requests` for v2 in the window, where a failure is an HTTP 5xx **or** a timeout (API Gateway 504 / no response within 180 s). Source: per-version request metric emitted by the handlers, cross-checked with API Gateway `5XXError` | **≤ 5%** | Roll back to v1 |
| 2 | **Latency** - v2 p95 | 95th percentile of v2 end-to-end handler time in the window, from the per-version latency metric (Lambda `Duration` as a cross-check). v1's p95 is shown beside it | **≤ 45 s** (v1 reported, not gated) | Roll back to v1 |
| 3a | **Correctness (rules)** - v2 response validity | % of v2 HTTP 200 responses that pass **all** of: `verdict` recorded; `risk_tier`, `confidence`, `recommended_action` are valid enum values; `error` is null; `evidence` is a non-empty list of strings; `report_markdown` present; no `version` field; and a matching row exists in DynamoDB with the same `risk_tier` | **≥ 95%** | Roll back to v1 |
| 3b | **Correctness (consistency with v1)** - tier agreement | For each test domain, compare v2's `risk_tier` with v1's for the same domain in the same window. Tiers are ordered `benign < low < medium < high < critical`. Metric: % of v2 results **within one tier** of v1 | **≥ 80%** within one tier, and **≤ 5%** "severe" (3+ tiers apart) | Roll back to v1. Every severe case is reviewed by hand before the step is retried |
| 4 | **Cost** - v2 cost per request | Mean of `input_tokens × input price + output_tokens × output price` over v2 records in the window (tokens are stored per run in DynamoDB). v1's cost is Lambda GB-seconds plus API Gateway, shown beside it | **≤ $0.10** per request, **and** mean tokens ≤ **12,000 in / 1,500 out** | Roll back to v1 |
| 5 | **Credit precondition** - model balance covers the test | Anthropic credit balance, checked **before the canary starts and before each step**, against the estimated cost of the remaining steps (§1 volume × measured cost per request). Also record whether auto-reload is on | Balance **≥ 1.5 × estimated remaining cost** | Do not start, or do not advance to the next step, until credit is topped up. If credit runs out mid-step, discard that step's results (the errors are not v2 defects) and roll back to v1 |

Two rules apply to every row:

- **Any single violation at a step triggers rollback.** There is no averaging across criteria.
- **A rolled-back step is not retried until the cause is understood and written down.**

---

## 3. Why these values

### Availability: ≤ 5% failures

- v2 depends on four things outside our control: the Anthropic API, VirusTotal's rate limit, the target
  site responding, and the model producing a valid tool call. We have already seen real failures
  from these (a revoked API key surfaced as an error, and the verdict-formatting issue described in
  `agent-design.md`).
- 5% is loose enough to tolerate the odd upstream hiccup but tight enough that a real defect (for
  example a bad deploy) fails immediately.
- **Sample size caveat:** at the 10% step there are only about 12 v2 requests, so a single failure is
  already 8% and trips the threshold. That is intentional: the first step is the cheapest place to
  discover a problem, and a false rollback costs a few minutes.

### Latency: p95 ≤ 45 s

- Observed v2 runs so far: roughly **8-20 s** end to end for four to five tool calls, with an
  occasional run over a minute (noted in `openapi.yaml`). The Lambda timeout and the API Gateway
  integration timeout are both **180 s**, so a request cannot hang forever, but 180 s is a
  failure from a user's point of view.
- 45 s is about 2-3× the typical run: it tolerates a slow target site or a long investigation, and still
  catches a regression such as the agent looping to its 12-iteration cap.
- The comparison to v1 is reported but **not gated**: an LLM agent that calls several tools will always be
  slower than a fixed rule set, so "v2 must be as fast as v1" would fail by design. The criterion asks
  whether v2 is fast enough to be usable.
- *Provisional:* the baseline run may justify raising or lowering this.

### Correctness: two checks, because a successful response can still be wrong

The assignment is explicit that an agent can return HTTP 200 and still be wrong, so error rate alone is not enough.

- **3a (rules)** catches responses that are valid JSON but unusable. It matters because of a known
  issue: v2 occasionally produces a malformed `submit_verdict` call, and a run can end with HTTP 200,
  an `error` string and no verdict. 95% (not 100%) reflects that this has happened and is documented
  as unresolved. Checking DynamoDB also covers **data consistency**: what we return must match what we store.
- **3b (agreement with v1)** compares the two versions on the same input, which is the migration
  question: does the AI version reach conclusions broadly in line with the rule-based one?
  - **Within one tier**, not exact match, because v2 is *meant* to differ in judgement (for example it
    ranks a freshly registered, unflagged lookalike above one many vendors already flag). Exact
    agreement would penalise the very behaviour v2 exists for. Adjacent-tier differences are expected.
  - **Severe disagreements (3+ tiers)**, such as v1 saying `benign` and v2 saying `critical`, are the
    ones that matter to a SOC analyst, so they are capped at 5% and always hand-reviewed. If v2 turns
    out to be right, we record that rather than counting v1 as the truth.
  - Requires the **real v1** (a placeholder that always returns `medium` makes this meaningless).

### Cost: ≤ $0.10 per request and a token ceiling

- Observed v2 usage is about **7,800 input / 800 output tokens** per run. The $0.10 ceiling is
  roughly 2-3× that at typical model prices, leaving headroom for longer investigations while
  catching a runaway loop (the 12-iteration cap bounds the worst case).
- The token ceilings (12,000 in / 1,500 out) are included because they do not depend on the price
  list, which should be confirmed against Anthropic's current pricing before the run.
- v1 will cost a fraction of a cent per request, so v2 will always lose a pure cost comparison.
  The criterion is therefore an **absolute cap and a reported ratio**, not "cheaper than v1". The
  report should state the trade honestly: higher cost, in exchange for judgement.
- Cost per request is a **measured and reported** figure (the assignment requires cost per request
  and totals for both versions), not a safety limit. Spend itself is bounded by prepaid credit, not by
  a budget, so a violation here is about v2 being more expensive than we accepted, not about money
  running away.
- *Provisional:* the token prices behind the dollar figures are assumed ($3 in / $15 out per million)
  and must be confirmed against Anthropic's pricing before the numbers go in the report.

### Credit precondition (replaces a spend cap)

- v2 calls the Anthropic API directly, so its cost is on Anthropic's invoice and **AWS Budgets cannot
  see it** (the AWS alerts at $0.001 and $1 only cover AWS services).
- The account uses **prepaid credit**, so the balance is already a hard ceiling: model spend cannot
  run away. A "stop at $X" rule would duplicate what the balance enforces.
- The real risk is the opposite one. If the balance runs out mid-step, the API rejects requests, v2
  returns errors, and the canary counts them as availability failures and rolls back for a reason
  that says nothing about v2's quality. Checking the balance first prevents that false result.
- The 1.5× margin exists because cost per run varies about 2×: tool-call retries took one observed run
  from about 7.8k to 18k input tokens.
- **Auto-reload changes the picture.** If it is on, the balance is not a ceiling. Record on or off
  before the run, and state it in the report.

---

## 4. Rollback and promotion

**Before step 1:** set the base to v1 (stage variable `fn=coen424-triage-v1-agent`), wait the 3-minute
settle period, confirm all traffic is on v1, then create the canary pointing at v2.

| Event | Command (all via `scripts/migrate_prod_stage_variable.ps1` style API Gateway calls) |
| --- | --- |
| Next step | Set the canary `percentTraffic` to 10 / 25 / 50 |
| **Rollback** | Set the canary `percentTraffic` to **0**; all traffic stays on the v1 base. Allow the 3-minute settle before confirming |
| **Promotion** | Make the canary deployment the base and set `fn=coen424-triage-v2-agent`, then remove the canary settings |

### Demo plan: one promotion and one rollback

1. Run 10% and 25% with the normal thresholds: **both promote.**
2. Run 50% with a **deliberately tightened demo threshold** (for example latency p95 ≤ 10 s, below
   v2's normal range): the criterion is violated, so **roll back to v1**. This is the rollback demonstration.
3. Restore the real thresholds, rerun 50%, then **promote** to 100%. This is the promotion demonstration.

This follows the assignment's suggested method (tighten a threshold) and avoids breaking an external
API on camera. Record a backup video of the dashboard in case the live demo fails.

---

## 5. Prerequisites and open issues

| Item | Why it matters | Status |
| --- | --- | --- |
| Real v1 deployed | Criterion 3b is meaningless against the placeholder | **Done:** Jon's `baseline.py`, deployed as `coen424-triage-v1-agent` |
| Per-version metrics (CloudWatch EMF) | The client cannot tell versions apart by design, so request counts, failures and latency per version must be emitted by the handlers themselves. Also feeds the dashboard | **Done:** both handlers emit them; dashboard `coen424-canary` |
| Cache VirusTotal / ipinfo lookups for the fixed test pool | VirusTotal's free tier is about 4 requests/min; 10 requests/min of load would hit it and distort both versions | Not built; decide before the load test |
| Anthropic credit balance ≥ 1.5 × estimated test cost; note whether auto-reload is on | Credit is prepaid, so a low balance mid-test shows up as v2 errors and a false rollback | Alex to check before starting |
| Confirm Anthropic token prices | Dollar figures (criterion 4, dashboard) are computed from assumed prices | Alex to confirm, then rerun `scripts/create_dashboard.py` with the real values |
| Test-domain pool with expected tier bands | Optional ground truth beyond v1 agreement; also fixes the load | Team to choose (about 12 domains) |
| Rollback point | Pre-migration deployment `j9z3zk`; migration deployment `eqiq88` | Saved |
| Detailed API Gateway metrics | Enabled on `prod`; billed like custom metrics | Done |

## 6. What to edit later

Everything in the Threshold column, plus the parameters in §1 (rate, window, settle time). The
structure of the table (metric, measurement, threshold, action) is what the assignment fixes; the
numbers are ours to tune once the baseline run has real data.
