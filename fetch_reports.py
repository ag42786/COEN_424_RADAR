"""Pull stored triage runs out of DynamoDB and write them to reports/ as markdown.

    python fetch_reports.py                            # latest run for every domain
    python fetch_reports.py blackstonegriddles.ca      # latest run for one domain
    python fetch_reports.py blackstonegriddles.ca --all  # every run for that domain

Filenames carry the run_id, so a file on disk maps back to exactly one record.
"""

import argparse
import sys

import boto3
from boto3.dynamodb.conditions import Key

from report import REPORTS_DIR, _slug

TABLE_NAME = "coen424-triage-runs"


def _filename(item: dict) -> str:
    """Derive a filename that traces back to the record it came from."""
    run_id = item.get("run_id", "unknown")
    timestamp, _, version = run_id.partition("#")
    stamp = timestamp.replace("-", "").replace(":", "")
    return f"{_slug(item.get('domain', 'unknown'))}-{stamp}-{version or 'v?'}.md"


def _latest_per_domain(items: list[dict]) -> list[dict]:
    """Newest run for each domain. run_id starts with an ISO timestamp, so a
    plain reverse sort is chronological."""
    newest: dict[str, dict] = {}
    for item in sorted(items, key=lambda i: i.get("run_id", ""), reverse=True):
        newest.setdefault(item.get("domain", ""), item)
    return list(newest.values())


def fetch(domain: str | None, every: bool, profile: str) -> list[dict]:
    table = boto3.Session(profile_name=profile).resource("dynamodb").Table(TABLE_NAME)

    if domain:
        response = table.query(
            KeyConditionExpression=Key("domain").eq(domain),
            ScanIndexForward=False,  # newest first
            **({} if every else {"Limit": 1}),
        )
        return response.get("Items", [])

    # No domain given: pull everything, then reduce. The table is small enough
    # that a scan is fine; this would need the version-assessed_at index if it
    # ever grows.
    items: list[dict] = []
    kwargs: dict = {}
    while True:
        page = table.scan(**kwargs)
        items.extend(page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    return items if every else _latest_per_domain(items)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("domain", nargs="?", help="only this domain (default: all)")
    parser.add_argument("--all", action="store_true", help="every run, not just the latest")
    parser.add_argument("--profile", default="coen424-deploy", help="AWS profile")
    args = parser.parse_args()

    try:
        items = fetch(args.domain, args.all, args.profile)
    except Exception as exc:
        print(f"Could not read {TABLE_NAME}: {type(exc).__name__}: {exc}")
        print(f"If the session expired: aws sso login --profile {args.profile}")
        return 1

    if not items:
        print("No matching runs found.")
        return 0

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    written = 0

    for item in sorted(items, key=lambda i: i.get("run_id", "")):
        markdown = item.get("report_markdown")
        if not markdown:
            print(f"  skipped {item.get('run_id')} - no report_markdown stored")
            continue

        path = REPORTS_DIR / _filename(item)
        path.write_text(markdown, encoding="utf-8")
        written += 1
        print(f"  {item.get('risk_tier', '?'):>8}  {path.name}")

    print(f"\n{written} report(s) written to {REPORTS_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
