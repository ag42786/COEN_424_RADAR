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
namespace Coen424/Triage). API Gateway and Lambda built-ins are cross-checks.

Canary traffic is SPARSE (a few requests per minute, for a few minutes), which
makes default CloudWatch charts draw isolated dots. So:
  * the top row is big "number for the whole window" tiles, which are never sparse;
  * request and failure charts fill empty minutes with zero, so they draw lines;
  * sparse measurements (latency, tokens, cost) use 5-minute bars, not dots;
  * the dashboard opens on the last hour.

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
API_NAME, STAGE = "coen424-triage-api", "prod"
V1_FUNCTION, V2_FUNCTION = "coen424-triage-v1-agent", "coen424-triage-v2-agent"

# Series colours: v1 blue, v2 orange - the same in every widget.
C1, C2, RED = "#1f77b4", "#ff7f0e", "#d62728"


def em(name, version, id_, stat="Sum", **opts):
    """One EMF metric for one version; hidden unless it is meant to be drawn."""
    return [NAMESPACE, name, "Version", version, {"stat": stat, "id": id_, **opts}]


def hidden(name, version, id_, stat="Sum"):
    return em(name, version, id_, stat, visible=False)


def expr(expression, label, id_, **opts):
    return [{"expression": expression, "label": label, "id": id_, **opts}]


def widget(x, y, w, h, title, metrics, annotations=None, period=60, stat="Sum", view="timeSeries", ymax=None, **extra):
    props = {"title": title, "metrics": metrics, "view": view, "region": REGION, "period": period, "stat": stat, **extra}
    if view != "singleValue":
        props["stacked"] = False
    if annotations:
        props["annotations"] = {"horizontal": annotations}
    if ymax is not None:
        # Pin the axis above the threshold line, or CloudWatch auto-scales to
        # the data and the rollback limit is drawn off-screen.
        props["yAxis"] = {"left": {"min": 0, "max": ymax}}
    return {"type": "metric", "x": x, "y": y, "width": w, "height": h, "properties": props}


def tile(x, title, metrics, w=6):
    """A big number computed over the whole time range shown."""
    return widget(x, 2, w, 4, title, metrics, view="singleValue", period=300,
                  setPeriodToTimeRange=True, sparkline=False)


def build(input_price: float, output_price: float) -> dict:
    cost = f"((i2*{input_price}+o2*{output_price})/1000000)"
    price_note = f"assumes ${input_price:g} in / ${output_price:g} out per M tokens"
    v2_base = [hidden("InputTokens", "v2", "i2"), hidden("OutputTokens", "v2", "o2"), hidden("Requests", "v2", "r2")]

    widgets = [
        {"type": "text", "x": 0, "y": 0, "width": 24, "height": 2, "properties": {"markdown":
            "## Canary: v1 (blue) vs v2 (orange)\n"
            "Thresholds in `DOCS/canary-criteria.md`; dashed red lines are the rollback limits. "
            "Ignore the first 3 minutes after any traffic change (a stage change takes 100-130 s to apply)."}},

        # --- headline numbers for the whole window --------------------------
        tile(0, "Requests served", [
            em("Requests", "v1", "tr1", label="v1", color=C1), em("Requests", "v2", "tr2", label="v2", color=C2)]),
        tile(6, "Failures (5xx + timeouts)", [
            em("Failures", "v1", "tf1", label="v1", color=C1), em("Failures", "v2", "tf2", label="v2", color=C2)]),
        tile(12, "p95 latency (ms) - limit 45,000", [
            em("LatencyMs", "v1", "tl1", "p95", label="v1", color=C1), em("LatencyMs", "v2", "tl2", "p95", label="v2", color=C2)]),
        tile(18, f"v2 est. cost per request ($) - limit 0.10", v2_base + [
            expr(f"{cost}/r2", "$ / request", "tc", color=C2)]),

        # --- traffic and availability over time ------------------------------
        widget(0, 6, 12, 6, "Requests per minute, by version", [
            hidden("Requests", "v1", "r1"), hidden("Requests", "v2", "r2"),
            expr("FILL(r1,0)", "v1", "q1", color=C1), expr("FILL(r2,0)", "v2", "q2", color=C2)]),
        widget(12, 6, 12, 6, "Availability: failure rate % - rollback above 5%", [
            hidden("Failures", "v1", "f1"), hidden("Requests", "v1", "r1"),
            hidden("Failures", "v2", "f2"), hidden("Requests", "v2", "r2"),
            expr("IF(FILL(r1,0)>0, 100*FILL(f1,0)/FILL(r1,0), 0)", "v1 failure %", "e1", color=C1),
            expr("IF(FILL(r2,0)>0, 100*FILL(f2,0)/FILL(r2,0), 0)", "v2 failure %", "e2", color=C2)],
            annotations=[{"label": "rollback > 5%", "value": 5, "color": RED}], ymax=10),

        # --- latency, cost, tokens: lines WITH the rollback limit -------------
        # Lines, because CloudWatch ignores a pinned axis on bar charts, which
        # hides the limit line. FILL(..., REPEAT) carries the last measurement
        # across empty periods so sparse data still draws as a line. (Series ids
        # must start with a lowercase letter.)
        widget(0, 12, 8, 6, "Latency: p95 (ms) - rollback above 45,000 (last value carried forward)", [
            em("LatencyMs", "v1", "l1", "p95", visible=False), em("LatencyMs", "v2", "l2", "p95", visible=False),
            expr("FILL(l1,REPEAT)", "v1 p95", "lat1", color=C1), expr("FILL(l2,REPEAT)", "v2 p95", "lat2", color=C2)],
            annotations=[{"label": "rollback > 45 s", "value": 45000, "color": RED}], period=300, ymax=75000),
        widget(8, 12, 8, 6, f"v2 est. cost per request ($) - rollback above 0.10", v2_base + [
            expr(f"FILL({cost}/r2,REPEAT)", "$ / v2 request", "cl", color=C2)],
            annotations=[{"label": "rollback > $0.10", "value": 0.10, "color": RED}], period=300, ymax=0.14),
        widget(16, 12, 8, 6, "v2 tokens per request (avg) - input ceiling 12,000", v2_base + [
            expr("FILL(i2/r2,REPEAT)", "input tokens", "ti", color=C2), expr("FILL(o2/r2,REPEAT)", "output tokens", "to", color="#9467bd")],
            annotations=[{"label": "input ceiling 12,000", "value": 12000, "color": RED}], period=300, ymax=40000),

        # --- the same three as bars, per 5-minute bucket (no limit line: ------
        # --- CloudWatch bar charts auto-scale and would hide it) --------------
        widget(0, 18, 8, 6, "Latency p95 (ms), bars per 5 min", [
            em("LatencyMs", "v1", "b1", "p95", label="v1", color=C1), em("LatencyMs", "v2", "b2", "p95", label="v2", color=C2)],
            period=300, view="bar"),
        widget(8, 18, 8, 6, f"v2 est. cost per request ($), bars per 5 min ({price_note})", v2_base + [
            expr(f"{cost}/r2", "$ / v2 request", "cb", color=C2)], period=300, view="bar"),
        widget(16, 18, 8, 6, "v2 tokens per request (avg), bars per 5 min", v2_base + [
            expr("i2/r2", "input tokens", "ti", color=C2), expr("o2/r2", "output tokens", "to", color="#9467bd")],
            period=300, view="bar"),

        # --- spend and cross-check ---------------------------------------------
        widget(0, 24, 12, 6, f"Cumulative est. v2 spend ($), compare with credit balance ({price_note})", [
            hidden("InputTokens", "v2", "i2"), hidden("OutputTokens", "v2", "o2"),
            expr(f"RUNNING_SUM(FILL({cost},0))", "cumulative $", "cs", color=C2)], period=300),
        widget(12, 24, 12, 6, "Cross-check: API Gateway requests and 5xx (prod stage)", [
            ["AWS/ApiGateway", "Count", "ApiName", API_NAME, "Stage", STAGE, {"stat": "Sum", "id": "gc", "visible": False}],
            ["AWS/ApiGateway", "5XXError", "ApiName", API_NAME, "Stage", STAGE, {"stat": "Sum", "id": "g5", "visible": False}],
            expr("FILL(gc,0)", "requests", "gcf"), expr("FILL(g5,0)", "5xx", "g5f", color=RED)]),
    ]
    # Open on the last hour: canary traffic is a few minutes long, so a wider
    # window squashes everything against the right edge.
    return {"start": "-PT1H", "widgets": widgets}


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
