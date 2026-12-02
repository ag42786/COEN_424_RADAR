"""Judge correctness (criteria 3a and 3b) from the results already stored in DynamoDB.

    python canary/analyze_stored_runs.py                 # runs from 2026-12-02 onward
    python canary/analyze_stored_runs.py --since 2026-12-02T13:00:00Z

Every request to either version is stored, so a canary window can be analysed
after the fact without a live runner:

  3a  contract validity: each v2 record has a verdict, valid enum values, a
      non-empty evidence list of strings, and no error.
  3b  agreement with v1: for each domain, v2's tier is compared with v1's tier
      (v1 is deterministic, so its most common tier for the domain is the
      reference). Reports % within one tier and % three or more tiers apart.
  +   in-band: how often each version lands inside the analyst's expected band
      from canary/pool.json (pool domains only).
"""

import argparse
import collections
import json
import sys
from pathlib import Path

import boto3

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import runner  # noqa: E402

TABLE = "coen424-triage-runs"


def load_rows(profile: str, since: str) -> list[dict]:
    table = boto3.Session(profile_name=profile, region_name="us-east-1").resource("dynamodb").Table(TABLE)
    kwargs = {"ExpressionAttributeNames": {"#d": "domain", "#e": "error"},
              "ProjectionExpression": "#d, run_id, version, risk_tier, confidence, recommended_action, verdict_recorded, #e, evidence, input_tokens"}
    rows = []
    while True:
        page = table.scan(**kwargs)
        rows += page["Items"]
        if "LastEvaluatedKey" not in page:
            return [r for r in rows if r["run_id"] >= since]
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def stored_problems(row: dict) -> list[str]:
    problems = []
    if not row.get("verdict_recorded"):
        problems.append("no verdict recorded")
    if row.get("risk_tier") not in runner.TIERS:
        problems.append(f"invalid tier {row.get('risk_tier')!r}")
    if row.get("confidence") not in runner.CONFIDENCES:
        problems.append("invalid confidence")
    if row.get("recommended_action") not in runner.ACTIONS:
        problems.append("invalid action")
    evidence = row.get("evidence")
    if not (isinstance(evidence, list) and evidence and all(isinstance(e, str) and e.strip() for e in evidence)):
        problems.append("evidence empty or malformed")
    if row.get("error"):
        problems.append(f"error: {str(row['error'])[:60]}")
    return problems


def analyse(rows: list[dict], pool: dict[str, dict]) -> dict:
    v1 = [r for r in rows if r["version"] == "v1"]
    v2 = [r for r in rows if r["version"] == "v2"]
    v1_tier = {}
    for domain in {r["domain"] for r in v1}:
        v1_tier[domain] = collections.Counter(r["risk_tier"] for r in v1 if r["domain"] == domain).most_common(1)[0][0]

    bad = [(r["domain"], r["run_id"], stored_problems(r)) for r in v2 if stored_problems(r)]
    paired = [r for r in v2 if r["domain"] in v1_tier and r.get("risk_tier") in runner.TIERS]
    distance = lambda r: runner.tier_distance(r["risk_tier"], v1_tier[r["domain"]])
    within = [r for r in paired if distance(r) <= 1]
    severe = [r for r in paired if distance(r) >= 3]
    by_domain = {r["domain"]: pool[r["domain"]] for r in rows if r["domain"] in pool}

    def band(version_rows):
        scored = [r for r in version_rows if r["domain"] in by_domain]
        hit = [r for r in scored if runner.in_band(r.get("risk_tier"), by_domain[r["domain"]]["expected"])]
        return len(hit), len(scored)

    disagreements = collections.Counter((r["domain"], r["risk_tier"], v1_tier[r["domain"]]) for r in paired if distance(r) > 0)
    return {
        "rows": {"v1": len(v1), "v2": len(v2)},
        "3a_valid": (len(v2) - len(bad), len(v2)), "3a_problems": bad,
        "3b_paired": len(paired), "3b_within_one": len(within), "3b_severe": len(severe),
        "in_band": {"v1": band(v1), "v2": band(v2)},
        "domains_compared": len({r["domain"] for r in paired}),
        "disagreements": disagreements,
    }


def pct(a, b):
    return "n/a" if not b else f"{100 * a / b:.1f}%"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--profile", default="coen424-deploy")
    parser.add_argument("--since", default="2026-12-02T00:00:00Z", help="only runs at or after this UTC time")
    args = parser.parse_args()

    pool = {e["candidate"]: e for e in runner.load_pool()}
    rows = load_rows(args.profile, args.since)
    result = analyse(rows, pool)
    c = criteria = runner.load_json(runner.CRITERIA_FILE)

    valid, total = result["3a_valid"]
    print(f"runs since {args.since}: v1={result['rows']['v1']}  v2={result['rows']['v2']}  ({result['domains_compared']} domains compared)")
    print(f"3a contract validity (v2):  {valid}/{total} = {pct(valid, total)}   threshold >= {c['contract_valid_min_pct']}%")
    for domain, run_id, problems in result["3a_problems"]:
        print(f"      problem: {domain[:30]} {run_id}: {', '.join(problems)}")
    print(f"3b within one tier of v1:   {result['3b_within_one']}/{result['3b_paired']} = {pct(result['3b_within_one'], result['3b_paired'])}   threshold >= {c['within_one_tier_min_pct']}%")
    print(f"3b severe (3+ tiers apart): {result['3b_severe']}/{result['3b_paired']} = {pct(result['3b_severe'], result['3b_paired'])}   threshold <= {c['severe_disagreement_max_pct']}%")
    for v in ("v1", "v2"):
        hit, n = result["in_band"][v]
        print(f"in analyst's expected band ({v}): {hit}/{n} = {pct(hit, n)}   (pool domains only)")
    if result["disagreements"]:
        print("where v2 differs from v1:")
        for (domain, v2_tier, v1_tier), n in result["disagreements"].most_common():
            print(f"   {n:2}x {domain[:40]:40} v2={v2_tier:9} v1={v1_tier}")


if __name__ == "__main__":
    main()
