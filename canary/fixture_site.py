"""Static decoy sites for the canary test pool. Deployed as coen424-fixture-site.

Why this exists: a meaningful correctness test needs domains that really are
risky-looking (a page copying a brand's favicon and asking for a password), and
pointing load tests at real phishing sites is neither safe nor appropriate. The
project proposal recommends using domains the group controls, so these are
served from our own AWS account.

They are harmless: static HTML, a form that does nothing (no handler, no
network), and a favicon copied from python.org, which is the "legitimate brand"
the pool pairs them with. Nothing is collected.

One Lambda serves several HTTP APIs. Each API has its own hostname, so each
looks like a separate domain to the triage tools. The hostname's first label is
the API id, and FIXTURES (env var, JSON) maps API id -> kind.

Kinds, and what the triage rules should make of them:
  critical  password field + the brand's exact favicon + brand name in the text
  high      password field + brand name in the text and a brand-like title, no favicon
  medium    password field only, generic page
  redirect  302 to the real brand site (defensive-registration style)
"""

import base64
import json
import os
from pathlib import Path

FIXTURES = json.loads(os.environ.get("FIXTURES", "{}"))
BRAND_HOME = os.environ.get("BRAND_HOME", "https://www.python.org/")
_FAVICON_PATH = Path(__file__).with_name("favicon.bin")

_NOTE = "<!-- COEN424 test fixture: a static decoy page in the project's own AWS account. It handles no input. -->"


def _page(title: str, heading: str, text: str, icon: bool) -> str:
    icon_tag = '<link rel="icon" href="/favicon.ico">' if icon else ""
    return (
        f"<!doctype html><html><head><meta charset='utf-8'><title>{title}</title>{icon_tag}</head>"
        f"<body>{_NOTE}<h1>{heading}</h1><p>{text}</p>"
        "<form onsubmit='return false'><input name='user'><input type='password' name='pw'>"
        "<button>Sign in</button></form></body></html>"
    )


def _html(status: int, body: str, headers: dict | None = None) -> dict:
    return {"statusCode": status, "headers": {"Content-Type": "text/html; charset=utf-8", **(headers or {})}, "body": body}


def handler(event, context):
    host = (event.get("requestContext") or {}).get("domainName", "")
    kind = FIXTURES.get(host.split(".")[0], "medium")
    path = event.get("rawPath") or "/"

    if kind == "redirect":
        return {"statusCode": 302, "headers": {"Location": BRAND_HOME}, "body": ""}

    if path == "/favicon.ico":
        if kind == "critical" and _FAVICON_PATH.exists():
            return {
                "statusCode": 200,
                "headers": {"Content-Type": "image/x-icon"},
                "body": base64.b64encode(_FAVICON_PATH.read_bytes()).decode(),
                "isBase64Encoded": True,
            }
        return _html(404, "not found")

    if kind == "critical":
        return _html(200, _page(
            "Sign in - Python.org account", "Sign in to your python.org account",
            "Enter your python.org username and password to continue.", icon=True))
    if kind == "high":
        return _html(200, _page(
            "Welcome to Python.org - Member Sign In", "Python.org member sign in",
            "Sign in with your python.org credentials.", icon=False))
    return _html(200, _page(
        "Member Portal", "Member portal", "Please sign in to continue.", icon=False))
