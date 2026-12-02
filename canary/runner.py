"""Canary runner: test pool, load generation, per-step evaluation, and stage control.

    python canary/runner.py pool
    python canary/runner.py reference                       # run v1 directly on the pool, compare with expected bands
    python canary/runner.py plan                            # request counts and estimated cost per step
    python canary/runner.py stage status
    python canary/runner.py stage base   --version v1 --yes
    python canary/runner.py stage canary --percent 10 --yes
    python canary/runner.py run-step --percent 10 --yes     # canary -> settle -> load -> evaluate -> decision
    python canary/runner.py stage rollback --yes
    python canary/runner.py stage promote --yes
    python canary/runner.py evaluate --log canary/runs/step-10.jsonl

How the pieces fit (see DOCS/canary-criteria.md):
  * The client cannot tell v1 from v2, by design. So after a step, each 200 response
    is matched to its stored DynamoDB row ("<run_id>#v1" or "#v2") to learn which
    version served it. That drives the correctness checks (3a, 3b).
  * Availability, latency and token cost come from the per-version CloudWatch
    metrics the handlers emit (metrics.py), because failed requests carry no run_id.
  * Anything that changes the API needs --yes. Without it the runner prints what
    it WOULD do. Point it at another API with --api-id / --stage (the practice API
    from canary_poc/ is a safe target).
"""

import argparse
import json
import math
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
POOL_FILE = HERE / "pool.json"
FIXTURE_FILE = HERE / "fixtures.json"
CRITERIA_FILE = HERE / "criteria.json"
REFERENCE_FILE = HERE / "reference_v1.json"
RUNS_DIR = HERE / "runs"

REGION = "us-east-1"
API_ID, STAGE = "p8mtldhz88", "prod"
TABLE = "coen424-triage-runs"
V1_FN, V2_FN = "coen424-triage-v1-agent", "coen424-triage-v2-agent"

TIERS = ["benign", "low", "medium", "high", "critical"]
CONFIDENCES = {"high", "medium", "low"}
ACTIONS = {"takedown_request", "escalate_to_analyst", "monitor", "no_action"}
RESPONSE_KEYS = {
    "run_id", "domain", "brand", "risk_tier", "confidence", "recommended_action", "summary",
    "evidence", "tools_called", "duration_ms", "input_tokens", "output_tokens", "error", "report_markdown",
}


# --------------------------------------------------------------------------- pool

def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_pool() -> list[dict]:
    """Pool entries with fixture candidates resolved to real hostnames."""
    entries = load_json(POOL_FILE)["entries"]
    fixtures = load_json(FIXTURE_FILE)["fixtures"] if FIXTURE_FILE.exists() else {}
    resolved = []
    for entry in entries:
        entry = dict(entry)
        if entry["candidate"].startswith("fixture:"):
            kind = entry["candidate"].split(":", 1)[1]
            if kind not in fixtures:
                raise SystemExit(f"pool entry '{entry['id']}' needs fixture '{kind}': run python canary/fixtures.py create")
            entry["candidate"] = fixtures[kind]["domain"]
        resolved.append(entry)
    return resolved


def pool_problems(entries: list[dict]) -> list[str]:
    problems, seen = [], set()
    for entry in entries:
        for field in ("id", "candidate", "brand", "expected"):
            if field not in entry:
                problems.append(f"entry missing '{field}': {entry}")
        low, high = (entry.get("expected") or [None, None])[:2]
        if low not in TIERS or high not in TIERS:
            problems.append(f"{entry.get('id')}: expected band must use {TIERS}")
        elif TIERS.index(low) > TIERS.index(high):
            problems.append(f"{entry.get('id')}: band is reversed ({low} > {high})")
        if entry.get("id") in seen:
            problems.append(f"duplicate id {entry.get('id')}")
        seen.add(entry.get("id"))
    return problems


def tier_distance(a: str, b: str) -> int:
    return abs(TIERS.index(a) - TIERS.index(b))


def in_band(tier: str | None, band: list[str]) -> bool:
    return tier in TIERS and TIERS.index(band[0]) <= TIERS.index(tier) <= TIERS.index(band[1])


# --------------------------------------------------------------------------- contract and judging (pure)

def contract_problems(body: dict) -> list[str]:
    """Why a 200 response would fail criterion 3a (rules). Empty list = valid."""
    problems = []
    keys = set(body)
    if keys - RESPONSE_KEYS:
        problems.append(f"unexpected keys: {sorted(keys - RESPONSE_KEYS)}")  # includes any 'version' leak
    if RESPONSE_KEYS - keys:
        problems.append(f"missing keys: {sorted(RESPONSE_KEYS - keys)}")
    if body.get("risk_tier") not in TIERS:
        problems.append(f"invalid risk_tier {body.get('risk_tier')!r}")
    if body.get("confidence") not in CONFIDENCES:
        problems.append(f"invalid confidence {body.get('confidence')!r}")
    if body.get("recommended_action") not in ACTIONS:
        problems.append(f"invalid recommended_action {body.get('recommended_action')!r}")
    evidence = body.get("evidence")
    if not (isinstance(evidence, list) and evidence and all(isinstance(e, str) and e.strip() for e in evidence)):
        problems.append("evidence must be a non-empty list of strings")
    if body.get("error") is not None:
        problems.append(f"error is set: {str(body.get('error'))[:80]}")
    if not (isinstance(body.get("summary"), str) and body["summary"].strip()):
        problems.append("summary missing")
    if not (isinstance(body.get("report_markdown"), str) and body["report_markdown"].strip()):
        problems.append("report_markdown missing")
    if "#" in str(body.get("run_id", "")):
        problems.append("run_id leaks the version suffix")
    return problems


def pct(part: int, whole: int) -> float | None:
    return None if whole == 0 else 100.0 * part / whole


def correctness_stats(records: list[dict], reference: dict) -> dict:
    """Criteria 3a / 3b from attributed records (each has 'version')."""
    v2 = [r for r in records if r.get("status") == 200 and r.get("version") == "v2"]
    valid = [r for r in v2 if not r["problems"] and r.get("stored_match") is not False]
    paired = [r for r in v2 if r["entry_id"] in reference and reference[r["entry_id"]].get("tier") in TIERS and r.get("tier") in TIERS]
    within = [r for r in paired if tier_distance(r["tier"], reference[r["entry_id"]]["tier"]) <= 1]
    severe = [r for r in paired if tier_distance(r["tier"], reference[r["entry_id"]]["tier"]) >= 3]
    return {
        "v2_ok_responses": len(v2), "contract_valid": len(valid), "contract_valid_pct": pct(len(valid), len(v2)),
        "paired": len(paired), "within_one": len(within), "within_one_pct": pct(len(within), len(paired)),
        "severe": len(severe), "severe_pct": pct(len(severe), len(paired)),
        "severe_cases": [(r["entry_id"], r["tier"], reference[r["entry_id"]]["tier"]) for r in severe],
    }


def band_stats(records: list[dict], pool: dict[str, dict], version: str) -> float | None:
    rows = [r for r in records if r.get("status") == 200 and r.get("version") == version and r["entry_id"] in pool]
    return pct(sum(in_band(r.get("tier"), pool[r["entry_id"]]["expected"]) for r in rows), len(rows))


def judge(metrics: dict, correctness: dict, criteria: dict) -> list[tuple]:
    """Rows of (criterion, measured, threshold, status). status: PASS / FAIL / NO DATA."""
    rows = []

    def gate(name, value, text, threshold_text, ok, enough=True):
        if value is None or not enough:
            rows.append((name, "no data" if value is None else text, threshold_text, "NO DATA"))
        else:
            rows.append((name, text, threshold_text, "PASS" if ok else "FAIL"))

    m2 = metrics.get("v2", {})
    enough = (m2.get("requests") or 0) >= criteria["min_v2_requests_for_a_verdict"]
    fail_pct = pct(m2.get("failures", 0), m2.get("requests", 0))
    gate("1 availability: v2 failure rate", fail_pct, f"{fail_pct:.1f}%" if fail_pct is not None else "", f"<= {criteria['availability_max_pct']}%",
         fail_pct is not None and fail_pct <= criteria["availability_max_pct"], enough)
    p95 = m2.get("p95_ms")
    gate("2 latency: v2 p95", p95, f"{p95/1000:.1f}s" if p95 is not None else "", f"<= {criteria['latency_p95_max_ms']/1000:.0f}s",
         p95 is not None and p95 <= criteria["latency_p95_max_ms"], enough)
    c = correctness
    gate("3a correctness: contract valid", c["contract_valid_pct"], f"{c['contract_valid_pct']:.1f}% of {c['v2_ok_responses']}" if c["contract_valid_pct"] is not None else "",
         f">= {criteria['contract_valid_min_pct']}%", (c["contract_valid_pct"] or 0) >= criteria["contract_valid_min_pct"], c["v2_ok_responses"] >= criteria["min_v2_requests_for_a_verdict"])
    gate("3b agreement: within one tier of v1", c["within_one_pct"], f"{c['within_one_pct']:.1f}% of {c['paired']}" if c["within_one_pct"] is not None else "",
         f">= {criteria['within_one_tier_min_pct']}%", (c["within_one_pct"] or 0) >= criteria["within_one_tier_min_pct"], c["paired"] >= criteria["min_v2_requests_for_a_verdict"])
    gate("3b agreement: severe (3+ tiers apart)", c["severe_pct"], f"{c['severe_pct']:.1f}%" if c["severe_pct"] is not None else "",
         f"<= {criteria['severe_disagreement_max_pct']}%", (c["severe_pct"] or 0) <= criteria["severe_disagreement_max_pct"], c["paired"] >= criteria["min_v2_requests_for_a_verdict"])
    cost = m2.get("cost_per_request_usd")
    gate("4 cost: v2 $ per request", cost, f"${cost:.4f}" if cost is not None else "", f"<= ${criteria['cost_per_request_max_usd']:.2f}",
         cost is not None and cost <= criteria["cost_per_request_max_usd"], enough)
    tin, tout = m2.get("mean_input_tokens"), m2.get("mean_output_tokens")
    gate("4 cost: mean tokens in / out", tin, f"{tin:,.0f} / {tout:,.0f}" if tin is not None else "",
         f"<= {criteria['mean_input_tokens_max']:,} / {criteria['mean_output_tokens_max']:,}",
         tin is not None and tin <= criteria["mean_input_tokens_max"] and tout <= criteria["mean_output_tokens_max"], enough)
    return rows


def decision(rows: list[tuple]) -> str:
    if any(r[3] == "FAIL" for r in rows):
        return "ROLLBACK"
    if any(r[3] == "NO DATA" for r in rows):
        return "INCONCLUSIVE"
    return "PROMOTE"


def print_table(rows: list[tuple]) -> None:
    width = max(len(r[0]) for r in rows)
    for name, measured, threshold, status in rows:
        print(f"  {status:8} {name:<{width}}  {measured:<22} (threshold {threshold})")


# --------------------------------------------------------------------------- AWS

def session(profile: str):
    import boto3
    return boto3.Session(profile_name=profile, region_name=REGION)


def invoke_lambda(sess, function: str, candidate: str, brand: str) -> dict:
    result = sess.client("lambda").invoke(FunctionName=function, Payload=json.dumps({"domain": candidate, "brand": brand}).encode())
    outer = json.loads(result["Payload"].read())
    if "errorMessage" in outer:
        return {"status": 500, "error": outer["errorMessage"]}
    body = json.loads(outer.get("body") or "{}")
    body["status"] = outer.get("statusCode")
    return body


def attribute_versions(sess, records: list[dict]) -> None:
    """Match each 200 response to its stored row to learn which version served it."""
    todo = [r for r in records if r.get("status") == 200 and r.get("run_id") and r.get("resp_domain")]
    keys = []
    for r in todo:
        for version in ("v1", "v2"):
            keys.append({"domain": {"S": r["resp_domain"]}, "run_id": {"S": f"{r['run_id']}#{version}"}})
    found = {}
    client = sess.client("dynamodb")
    for i in range(0, len(keys), 100):
        batch = {TABLE: {"Keys": keys[i:i + 100], "ProjectionExpression": "#d, run_id, risk_tier", "ExpressionAttributeNames": {"#d": "domain"}}}
        for _ in range(5):
            response = client.batch_get_item(RequestItems=batch)
            for item in response["Responses"].get(TABLE, []):
                found[(item["domain"]["S"], item["run_id"]["S"])] = item.get("risk_tier", {}).get("S")
            batch = response.get("UnprocessedKeys") or {}
            if not batch:
                break
    for r in todo:
        hits = [v for v in ("v1", "v2") if (r["resp_domain"], f"{r['run_id']}#{v}") in found]
        r["version"] = hits[0] if len(hits) == 1 else ("ambiguous" if hits else None)
        if len(hits) == 1:
            r["stored_match"] = found[(r["resp_domain"], f"{r['run_id']}#{hits[0]}")] == r.get("tier")


def window_metrics(sess, start: datetime, end: datetime, criteria: dict) -> dict:
    """Per-version Requests, Failures, p95 latency and tokens over [start, end] from CloudWatch."""
    start = start.replace(second=0, microsecond=0)
    period = max(60, int(math.ceil((end - start).total_seconds() / 60.0)) * 60)
    queries = []
    for v in ("v1", "v2"):
        for name, stat in (("Requests", "Sum"), ("Failures", "Sum"), ("InputTokens", "Sum"), ("OutputTokens", "Sum"), ("LatencyMs", "p95")):
            queries.append({"Id": f"{v}_{name}", "MetricStat": {"Metric": {"Namespace": "Coen424/Triage", "MetricName": name,
                            "Dimensions": [{"Name": "Version", "Value": v}]}, "Period": period, "Stat": stat}, "ReturnData": True})
    data = sess.client("cloudwatch").get_metric_data(MetricDataQueries=queries, StartTime=start, EndTime=start + timedelta(seconds=period))
    raw = {r["Id"]: r["Values"] for r in data["MetricDataResults"]}
    out = {}
    for v in ("v1", "v2"):
        requests_ = sum(raw.get(f"{v}_Requests", []))
        tin, tout = sum(raw.get(f"{v}_InputTokens", [])), sum(raw.get(f"{v}_OutputTokens", []))
        out[v] = {
            "requests": int(requests_), "failures": int(sum(raw.get(f"{v}_Failures", []))),
            "p95_ms": max(raw[f"{v}_LatencyMs"]) if raw.get(f"{v}_LatencyMs") else None,
            "mean_input_tokens": tin / requests_ if requests_ else None, "mean_output_tokens": tout / requests_ if requests_ else None,
            "cost_per_request_usd": ((tin * criteria["input_price_per_mtok_usd"] + tout * criteria["output_price_per_mtok_usd"]) / 1e6 / requests_) if requests_ else None,
        }
    return out


# --------------------------------------------------------------------------- load

def send_one(url: str, index: int, entry: dict, timeout: float) -> dict:
    import requests
    record = {"i": index, "entry_id": entry["id"], "candidate": entry["candidate"], "brand": entry["brand"],
              "sent_at": datetime.now(timezone.utc).isoformat(), "status": None, "problems": []}
    started = time.monotonic()
    try:
        response = requests.post(url, json={"domain": entry["candidate"], "brand": entry["brand"]}, timeout=timeout)
        record["status"] = response.status_code
        record["latency_ms"] = round((time.monotonic() - started) * 1000)
        body = response.json() if response.content else {}
        if response.status_code == 200:
            record.update(run_id=body.get("run_id"), resp_domain=body.get("domain"), tier=body.get("risk_tier"),
                          confidence=body.get("confidence"), action=body.get("recommended_action"), error=body.get("error"),
                          problems=contract_problems(body))
    except Exception as exc:  # timeouts and resets count as failures; they have no status
        record["latency_ms"] = round((time.monotonic() - started) * 1000)
        record["net_error"] = f"{type(exc).__name__}: {exc}"[:160]
    return record


def schedule(entries: list[dict], count: int, seed: int) -> list[dict]:
    """A repeating shuffled cycle of the pool, so every entry is hit evenly."""
    rng, order = random.Random(seed), []
    while len(order) < count:
        cycle = list(entries)
        rng.shuffle(cycle)
        order.extend(cycle)
    return order[:count]


def run_load(url: str, entries: list[dict], rate_per_min: float, minutes: float, seed: int, timeout: float, log_path: Path) -> tuple[list[dict], datetime, datetime]:
    count = max(1, int(round(rate_per_min * minutes)))
    plan, interval = schedule(entries, count, seed), 60.0 / rate_per_min
    started_at, futures = datetime.now(timezone.utc), []
    t0 = time.monotonic()
    # Workers are sized so a slow v2 request (up to ~3 min) never delays the schedule.
    with ThreadPoolExecutor(max_workers=int(min(64, max(4, rate_per_min * 4)))) as pool:
        for i, entry in enumerate(plan):
            delay = t0 + i * interval - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            futures.append(pool.submit(send_one, url, i, entry, timeout))
            if (i + 1) % 10 == 0 or i + 1 == count:
                print(f"  sent {i + 1}/{count}", flush=True)
        records = [f.result() for f in futures]
    ended_at = datetime.now(timezone.utc)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return records, started_at, ended_at


# --------------------------------------------------------------------------- stage control

class Stage:
    def __init__(self, sess, api_id: str, stage: str, v1: str, v2: str):
        self.client, self.api_id, self.stage, self.v1, self.v2 = sess.client("apigateway"), api_id, stage, v1, v2

    def get(self) -> dict:
        return self.client.get_stage(restApiId=self.api_id, stageName=self.stage)

    def status_text(self) -> str:
        s, canary = self.get(), self.get().get("canarySettings")
        return (f"stage {self.stage}: deployment={s['deploymentId']} base fn={s.get('variables', {}).get('fn')} "
                + (f"canary={canary['percentTraffic']}% -> {canary['stageVariableOverrides'].get('fn')}" if canary else "canary=none"))

    def patch(self, ops: list[dict]) -> None:
        self.client.update_stage(restApiId=self.api_id, stageName=self.stage, patchOperations=ops)

    def set_base(self, fn: str) -> None:
        self.patch([{"op": "replace", "path": "/variables/fn", "value": fn}])

    def set_canary(self, percent: float, target: str) -> None:
        if self.get().get("canarySettings"):
            self.patch([{"op": "replace", "path": "/canarySettings/percentTraffic", "value": str(percent)}])
        else:
            self.client.create_deployment(restApiId=self.api_id, stageName=self.stage, description=f"canary {percent}% -> {target}",
                                          canarySettings={"percentTraffic": float(percent), "stageVariableOverrides": {"fn": target}, "useStageCache": False})

    def promote(self) -> str:
        canary = self.get().get("canarySettings")
        if not canary:
            raise SystemExit("no canary to promote")
        target = canary["stageVariableOverrides"]["fn"]
        self.patch([{"op": "replace", "path": "/deploymentId", "value": canary["deploymentId"]},
                    {"op": "replace", "path": "/variables/fn", "value": target},
                    {"op": "remove", "path": "/canarySettings"}])
        return target


def confirm(args, what: str) -> bool:
    if args.yes:
        print(f"  {what}")
        return True
    print(f"  DRY RUN (add --yes to do it): {what}")
    return False


# --------------------------------------------------------------------------- commands

def cmd_pool(args):
    entries = load_pool()
    problems = pool_problems(entries)
    for e in entries:
        print(f"  {e['id']:<22} {e['candidate'][:42]:<42} vs {e['brand']:<14} expect {e['expected'][0]}..{e['expected'][1]}")
    print(f"{len(entries)} entries; " + ("OK" if not problems else "PROBLEMS:\n  " + "\n  ".join(problems)))
    return 1 if problems else 0


def cmd_reference(args):
    sess, entries = session(args.profile), load_pool()
    results, off = {}, 0
    print(f"running {args.function} directly on {len(entries)} pool entries (free for v1; writes v1 rows to DynamoDB)")
    for e in entries:
        body = invoke_lambda(sess, args.function, e["candidate"], e["brand"])
        tier = body.get("risk_tier")
        results[e["id"]] = {"tier": tier, "confidence": body.get("confidence"), "action": body.get("recommended_action"), "error": body.get("error")}
        ok = in_band(tier, e["expected"])
        off += not ok
        print(f"  {'ok ' if ok else 'OUT'} {e['id']:<22} {str(tier):<9} {str(body.get('confidence')):<7} expected {e['expected'][0]}..{e['expected'][1]}")
    REFERENCE_FILE.write_text(json.dumps({"function": args.function, "generated": datetime.now(timezone.utc).isoformat(), "results": results}, indent=2) + "\n")
    print(f"saved {REFERENCE_FILE.name}; {off} entr{'y' if off == 1 else 'ies'} outside the expected band")
    return 0


def cmd_plan(args):
    c = load_json(CRITERIA_FILE)
    print(f"{args.rate:g} req/min for {args.minutes:g} min per step = {round(args.rate * args.minutes)} requests per step "
          f"(settle {args.settle:g} min excluded; token prices ${c['input_price_per_mtok_usd']:g}/${c['output_price_per_mtok_usd']:g} per M, ASSUMED)")
    cost = lambda n_in, n_out: (n_in * c["input_price_per_mtok_usd"] + n_out * c["output_price_per_mtok_usd"]) / 1e6
    typical, heavy = cost(7800, 800), cost(18100, 1800)
    total_v2 = 0
    print(f"  {'step':<6} {'requests':>8} {'v2 runs':>8} {'typical $':>10} {'heavy $':>9}")
    for p in args.steps:
        n = round(args.rate * args.minutes * p / 100)
        total_v2 += n
        print(f"  {p:>4}%  {round(args.rate * args.minutes):>8} {n:>8} {n * typical:>10.2f} {n * heavy:>9.2f}")
    print(f"  total  {'':>8} {total_v2:>8} {total_v2 * typical:>10.2f} {total_v2 * heavy:>9.2f}")
    print(f"credit precondition (criterion 5): balance >= 1.5 x remaining estimate = ${1.5 * total_v2 * typical:.2f} typical / ${1.5 * total_v2 * heavy:.2f} heavy")
    return 0


def evaluate(sess, records: list[dict], start: datetime, end: datetime, criteria: dict, reference: dict, pool: dict) -> tuple[list[tuple], dict, dict]:
    attribute_versions(sess, records)
    metrics = window_metrics(sess, start, end, criteria)
    correctness = correctness_stats(records, reference)
    rows = judge(metrics, correctness, criteria)
    return rows, metrics, correctness


def report_evaluation(rows, metrics, correctness, records, pool) -> str:
    print_table(rows)
    served = {v: sum(1 for r in records if r.get("version") == v) for v in ("v1", "v2", "ambiguous")}
    unknown = sum(1 for r in records if r.get("status") == 200 and not r.get("version"))
    print(f"  served (from stored rows): v1={served['v1']} v2={served['v2']} unattributed={unknown}   "
          f"cloudwatch requests: v1={metrics['v1']['requests']} v2={metrics['v2']['requests']}")
    print(f"  info: v1 failure {pct(metrics['v1']['failures'], metrics['v1']['requests'])} %, v1 p95 {metrics['v1']['p95_ms']} ms; "
          f"in expected band: v1={band_stats(records, pool, 'v1')} %, v2={band_stats(records, pool, 'v2')} %")
    for entry_id, v2_tier, v1_tier in correctness["severe_cases"]:
        print(f"  SEVERE: {entry_id}: v2 said {v2_tier}, v1 said {v1_tier} - review by hand")
    result = decision(rows)
    print(f"  DECISION: {result}")
    return result


def cmd_evaluate(args):
    sess, criteria = session(args.profile), load_json(CRITERIA_FILE)
    records = [json.loads(line) for line in Path(args.log).read_text().splitlines() if line.strip()]
    reference = load_json(REFERENCE_FILE)["results"] if REFERENCE_FILE.exists() else {}
    if not reference:
        print("  note: no reference_v1.json - run 'reference' first; agreement checks (3b) will have no data")
    pool = {e["id"]: e for e in load_pool()}
    stamps = [datetime.fromisoformat(r["sent_at"]) for r in records]
    start = datetime.fromisoformat(args.start) if args.start else min(stamps)
    end = datetime.fromisoformat(args.end) if args.end else max(stamps) + timedelta(seconds=60)
    rows, metrics, correctness = evaluate(sess, records, start, end, criteria, reference, pool)
    return 0 if report_evaluation(rows, metrics, correctness, records, pool) == "PROMOTE" else 1


def make_stage(args) -> Stage:
    return Stage(session(args.profile), args.api_id, args.stage, args.v1, args.v2)


def cmd_stage(args):
    stage = make_stage(args)
    print("  " + stage.status_text())
    if args.action == "status":
        return 0
    if args.action == "base":
        fn = args.v1 if args.version == "v1" else args.v2
        if confirm(args, f"set base to {fn}") :
            stage.set_base(fn)
    elif args.action == "canary":
        if confirm(args, f"canary {args.percent}% -> {args.v2}"):
            stage.set_canary(args.percent, args.v2)
    elif args.action == "rollback":
        if confirm(args, "canary share -> 0% (all traffic on base)"):
            stage.set_canary(0, args.v2)
    elif args.action == "promote":
        if confirm(args, "promote: canary deployment becomes base, canary removed"):
            print(f"  promoted: all traffic now on {stage.promote()}")
    if args.yes:
        print("  " + stage.status_text() + "   (allow ~3 minutes for the change to fully apply)")
    return 0


def cmd_run_step(args):
    sess, criteria = session(args.profile), load_json(CRITERIA_FILE)
    stage, entries = make_stage(args), load_pool()
    if not REFERENCE_FILE.exists():
        raise SystemExit("run 'python canary/runner.py reference' first (the v1 reference verdicts for criterion 3b)")
    reference = load_json(REFERENCE_FILE)["results"]
    label = args.label or f"step-{args.percent:g}"
    url = args.url or f"https://{args.api_id}.execute-api.{REGION}.amazonaws.com/{args.stage}/triage"
    print(f"== {label}: canary {args.percent}%, settle {args.settle}s, measure {args.minutes} min at {args.rate}/min -> {url}")
    if not confirm(args, f"set canary to {args.percent}% on {args.api_id}/{args.stage}"):
        return 0
    stage.set_canary(args.percent, args.v2)
    print(f"  settling {args.settle}s (excluded from metrics)...", flush=True)
    time.sleep(args.settle)
    records, start, end = run_load(url, entries, args.rate, args.minutes, args.seed, args.timeout, RUNS_DIR / f"{label}.jsonl")
    print(f"  waiting {args.metric_lag}s for CloudWatch to publish the metrics...", flush=True)
    time.sleep(args.metric_lag)
    rows, metrics, correctness = evaluate(sess, records, start, end, criteria, reference, {e["id"]: e for e in entries})
    result = report_evaluation(rows, metrics, correctness, records, {e["id"]: e for e in entries})
    (RUNS_DIR / f"{label}.result.json").write_text(json.dumps({"decision": result, "rows": rows, "metrics": metrics, "correctness": correctness,
                                                              "window": [start.isoformat(), end.isoformat()]}, indent=2, default=str))
    if result == "ROLLBACK" and args.auto_rollback:
        stage.set_canary(0, args.v2)
        print("  AUTO-ROLLBACK: canary share set to 0%")
    return 0 if result == "PROMOTE" else 1


def cmd_load(args):
    entries = load_pool()
    if args.dry_run:
        for i, e in enumerate(schedule(entries, max(1, round(args.rate * args.minutes)), args.seed)[:30]):
            print(f"  t+{i * 60 / args.rate:6.1f}s  {e['id']}")
        return 0
    records, start, end = run_load(args.url, entries, args.rate, args.minutes, args.seed, args.timeout, Path(args.out))
    ok = [r for r in records if r["status"] == 200]
    print(f"  done: {len(ok)}/{len(records)} HTTP 200; window {start.isoformat()} .. {end.isoformat()}; log {args.out}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", default="coen424-deploy")
    sub = parser.add_subparsers(dest="command", required=True)

    def api_args(p):
        p.add_argument("--api-id", default=API_ID)
        p.add_argument("--stage", default=STAGE)
        p.add_argument("--v1", default=V1_FN, help="v1 function name (base)")
        p.add_argument("--v2", default=V2_FN, help="v2 function name (canary)")
        p.add_argument("--yes", action="store_true", help="actually change the API")

    sub.add_parser("pool", help="validate and show the test pool").set_defaults(fn=cmd_pool)

    p = sub.add_parser("reference", help="run v1 directly on the pool and save its verdicts")
    p.add_argument("--function", default=V1_FN)
    p.set_defaults(fn=cmd_reference)

    p = sub.add_parser("plan", help="request counts and estimated cost per step")
    p.add_argument("--rate", type=float, default=10.0)
    p.add_argument("--minutes", type=float, default=12.0)
    p.add_argument("--settle", type=float, default=3.0)
    p.add_argument("--steps", type=float, nargs="+", default=[10, 25, 50])
    p.set_defaults(fn=cmd_plan)

    p = sub.add_parser("stage", help="inspect or change the API stage")
    p.add_argument("action", choices=["status", "base", "canary", "rollback", "promote"])
    p.add_argument("--version", choices=["v1", "v2"], default="v1", help="for 'base'")
    p.add_argument("--percent", type=float, default=10.0, help="for 'canary'")
    api_args(p)
    p.set_defaults(fn=cmd_stage)

    p = sub.add_parser("load", help="send load only (no stage change, no evaluation)")
    p.add_argument("--url", default=f"https://{API_ID}.execute-api.{REGION}.amazonaws.com/{STAGE}/triage")
    p.add_argument("--rate", type=float, default=10.0, help="requests per minute")
    p.add_argument("--minutes", type=float, default=1.0)
    p.add_argument("--seed", type=int, default=424)
    p.add_argument("--timeout", type=float, default=175.0)
    p.add_argument("--out", default=str(RUNS_DIR / "load.jsonl"))
    p.add_argument("--dry-run", action="store_true", help="print the schedule only")
    p.set_defaults(fn=cmd_load)

    p = sub.add_parser("run-step", help="one canary step: set share, settle, load, evaluate, decide")
    p.add_argument("--percent", type=float, required=True)
    p.add_argument("--settle", type=float, default=180, help="seconds excluded from metrics after the change")
    p.add_argument("--minutes", type=float, default=12.0)
    p.add_argument("--rate", type=float, default=10.0, help="requests per minute")
    p.add_argument("--metric-lag", type=float, default=120, help="seconds to wait for CloudWatch before evaluating")
    p.add_argument("--seed", type=int, default=424)
    p.add_argument("--timeout", type=float, default=175.0)
    p.add_argument("--label")
    p.add_argument("--url")
    p.add_argument("--auto-rollback", action="store_true", help="set the canary to 0%% if the decision is ROLLBACK")
    api_args(p)
    p.set_defaults(fn=cmd_run_step)

    p = sub.add_parser("evaluate", help="judge a saved load log against the criteria")
    p.add_argument("--log", required=True)
    p.add_argument("--start")
    p.add_argument("--end")
    p.set_defaults(fn=cmd_evaluate)

    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
