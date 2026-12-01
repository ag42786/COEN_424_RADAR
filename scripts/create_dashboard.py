"""Create/update the CloudWatch dashboard used to judge the v1 -> v2 canary.

    python scripts/create_dashboard.py
    python scripts/create_dashboard.py --input-price 3 --output-price 15
    python scripts/create_dashboard.py --print      # show the JSON, create nothing

Widgets map to the rows of DOCS/canary-criteria.md, each with the threshold
drawn as a line:

    availability  -> failure rate by version        (<= 5 %)
    latency       -> p95 handler time by version    (<= 45 s)
    cost          -> tokens and estimated $/request (<= $0.10), plus a running total of
                     estimated spend to compare with the prepaid credit balance

Per-version data comes from the EMF metrics the handlers emit (metrics.py,
namespace Coen424/Triage). Lambda and API Gateway built-ins are included as
cross-checks.

Cost is computed from tokens and the prices passed in, because token prices
are not something AWS knows. The defaults are an ASSUMPTION - confirm them
against Anthropic's pricing for the model in agent.py and rerun with the right
values (re-running simply overwrites the dashboard).
"""

import argparse
import json

import boto3

NAMESPACE = "Coen424/Triage"
REGION = "us-east-1"
V1_FUNCTION = "coen424-triage-v1-agent"
V2_FUNCTION = "coen424-triage-v2-agent"
API_NAME, STAGE = "coen424-triage-api", "prod"

# Series colours: v1 blue, v2 orange - the same in every widget.
C1, C2 = "#1f77b4", "#ff7f0e"


def em(name, version, stat="Sum", **opts):
    """One EMF metric for one version."""
    return [NAMESPACE, name, "Version", version, {"stat": stat, **opts}]


def expr(expression, label, **opts):
    return [{"expression": expression, "label": label, **opts}]


def widget(x, y, w, h, title, metrics, annotations=None, period=60, stat="Sum", **extra):
    props = {"title": title, "metrics": metrics, "view": "timeSeries", "stacked": False,
             "region": REGION, "period": period, "stat": stat, **extra}
    if annotations:
        props["annotations"] = {"horizontal": annotations}
    return {"type": "metric", "x": x, "y": y, "width": w, "height": h, "properties": props}


def build(input_price: float, output_price: float) -> dict:
    # $ for one request's tokens, per version-v2 series ids i2/o2/r2.
    cost_expr = f"(i2*{input_price}+o2*{output_price})/1000000"
    price_note = f"assumes ${input_price:g} in / ${output_price:g} out per M tokens"

    widgets = [
        {"type": "text", "x": 0, "y": 0, "width": 24, "height": 3, "properties": {"markdown":
            "# Canary: v1 (blue) vs v2 (orange)\n"
            "Criteria and thresholds: `DOCS/canary-criteria.md`. Dashed lines are the rollback thresholds. "
            "**Ignore the first 3 minutes after any traffic change** - a stage change takes 100-130 s to apply."}},

        # --- traffic and availability -------------------------------------
        widget(0, 3, 12, 6, "Requests per minute, by version", [
            em("Requests", "v1", label="v1", color=C1),
            em("Requests", "v2", label="v2", color=C2)]),
        widget(12, 3, 12, 6, "Availability: failure rate % (5xx + timeouts) - threshold 5%", [
            em("Failures", "v1", id="f1", visible=False), em("Requests", "v1", id="r1", visible=False),
            em("Failures", "v2", id="f2", visible=False), em("Requests", "v2", id="r2", visible=False),
            expr("100*f1/r1", "v1 failure %", id="e1", color=C1),
            expr("100*f2/r2", "v2 failure %", id="e2", color=C2)],
            annotations=[{"label": "rollback > 5%", "value": 5}]),

        # --- latency ---------------------------------------------------------
        widget(0, 9, 12, 6, "Latency: p95 handler time (ms) - threshold 45,000", [
            em("LatencyMs", "v1", stat="p95", label="v1 p95", color=C1),
            em("LatencyMs", "v2", stat="p95", label="v2 p95", color=C2)],
            annotations=[{"label": "rollback > 45 s", "value": 45000}]),
        widget(12, 9, 12, 6, "Cross-check: Lambda Duration p95 (ms)", [
            ["AWS/Lambda", "Duration", "FunctionName", V1_FUNCTION, {"stat": "p95", "label": "v1", "color": C1}],
            ["AWS/Lambda", "Duration", "FunctionName", V2_FUNCTION, {"stat": "p95", "label": "v2", "color": C2}]]),

        # --- cost ------------------------------------------------------------
        widget(0, 15, 8, 6, "v2 tokens per request (avg)", [
            em("InputTokens", "v2", id="i2", visible=False), em("OutputTokens", "v2", id="o2", visible=False),
            em("Requests", "v2", id="r2", visible=False),
            expr("i2/r2", "input tokens / request", id="ti"),
            expr("o2/r2", "output tokens / request", id="to")],
            annotations=[{"label": "input ceiling", "value": 12000}]),
        widget(8, 15, 8, 6, f"v2 est. cost per request ($) - threshold 0.10 ({price_note})", [
            em("InputTokens", "v2", id="i2", visible=False), em("OutputTokens", "v2", id="o2", visible=False),
            em("Requests", "v2", id="r2", visible=False),
            expr(f"({cost_expr})/r2", "$ / v2 request", id="c", color=C2)],
            annotations=[{"label": "rollback > $0.10", "value": 0.10}]),
        # A running total for tracking credit use against the precondition in
        # the criteria doc. Deliberately no threshold line: spend is bounded by
        # the prepaid balance, not by a limit enforced here.
        widget(16, 15, 8, 6, f"Cumulative est. v2 spend ($), compare with credit balance ({price_note})", [
            em("InputTokens", "v2", id="i2", visible=False), em("OutputTokens", "v2", id="o2", visible=False),
            expr(f"RUNNING_SUM({cost_expr})", "cumulative $", id="cs", color=C2)],
            period=300),

        # --- API Gateway cross-check ---------------------------------------
        widget(0, 21, 12, 6, "Cross-check: API Gateway requests and 5xx (prod stage)", [
            ["AWS/ApiGateway", "Count", "ApiName", API_NAME, "Stage", STAGE, {"stat": "Sum", "label": "requests"}],
            ["AWS/ApiGateway", "5XXError", "ApiName", API_NAME, "Stage", STAGE, {"stat": "Sum", "label": "5xx", "color": "#d62728"}]]),
        widget(12, 21, 12, 6, "Cross-check: API Gateway latency p95 (ms)", [
            ["AWS/ApiGateway", "Latency", "ApiName", API_NAME, "Stage", STAGE, {"stat": "p95", "label": "p95"}]]),
    ]
    return {"widgets": widgets}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--name", default="coen424-canary")
    parser.add_argument("--profile", default="coen424-deploy")
    parser.add_argument("--input-price", type=float, default=3.0, help="USD per million input tokens (ASSUMED default)")
    parser.add_argument("--output-price", type=float, default=15.0, help="USD per million output tokens (ASSUMED default)")
    parser.add_argument("--print", action="store_true", help="print the dashboard JSON and exit")
    args = parser.parse_args()

    body = json.dumps(build(args.input_price, args.output_price))
    if args.print:
        print(json.dumps(json.loads(body), indent=2))
        return

    cloudwatch = boto3.Session(profile_name=args.profile, region_name=REGION).client("cloudwatch")
    result = cloudwatch.put_dashboard(DashboardName=args.name, DashboardBody=body)
    problems = result.get("DashboardValidationMessages") or []
    for problem in problems:
        print(f"validation: {problem.get('DataPath')}: {problem.get('Message')}")
    if problems:
        raise SystemExit("dashboard saved with validation messages above - fix before relying on it")
    print(f"dashboard '{args.name}' saved, no validation messages")
    print(f"https://{REGION}.console.aws.amazon.com/cloudwatch/home?region={REGION}#dashboards/dashboard/{args.name}")


if __name__ == "__main__":
    main()
