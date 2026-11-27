"""Run one real, billable analysis and report API duration/CORS without dumping the report."""

import json
import time
import urllib.error
import urllib.request

URL = "https://p8mtldhz88.execute-api.us-east-1.amazonaws.com/prod/triage"

if __name__ == "__main__":
    started = time.monotonic()
    request = urllib.request.Request(
        URL,
        data=json.dumps({"domain": "paypa1-secure.com", "brand": "paypal.com"}).encode(),
        headers={"Content-Type": "application/json", "Origin": "https://coen424-triage.pages.dev"},
    )
    try:
        with urllib.request.urlopen(request, timeout=145) as response:
            body = json.load(response)
            print(json.dumps({
                "status": response.status,
                "elapsed_seconds": round(time.monotonic() - started, 1),
                "cors": response.headers.get("Access-Control-Allow-Origin"),
                "has_report": bool(body.get("report_markdown")),
                "duration_ms": body.get("duration_ms"),
            }))
    except urllib.error.HTTPError as exc:
        print(exc.code, round(time.monotonic() - started, 1), dict(exc.headers), exc.read().decode())
        raise SystemExit(1)
