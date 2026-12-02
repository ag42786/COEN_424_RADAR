"""Create, list and remove the decoy fixture sites used by the canary test pool.

    python canary/fixtures.py create     # Lambda + one HTTP API per kind, writes canary/fixtures.json
    python canary/fixtures.py list
    python canary/fixtures.py destroy

Everything is created in the project's own AWS account and costs effectively
nothing while idle (a Lambda and four HTTP APIs, billed per request). The
hostnames are recorded in canary/fixtures.json, which pool.json refers to by
kind ("fixture:critical").

See canary/fixture_site.py for what each fixture serves and why.
"""

import argparse
import io
import json
import sys
import zipfile
from pathlib import Path
from urllib.parse import urljoin

import boto3
import requests
from bs4 import BeautifulSoup

HERE = Path(__file__).resolve().parent
FIXTURE_FILE = HERE / "fixtures.json"
REGION = "us-east-1"
FUNCTION = "coen424-fixture-site"
KINDS = ["critical", "high", "medium", "redirect"]
BRAND_URL = "https://www.python.org/"
# Reuse v1's role: it already exists and the deploy role may pass coen424-* roles.
# The fixture needs no AWS access of its own (it cannot even log, which is fine).
ROLE_FROM_FUNCTION = "coen424-triage-v1-agent"
TAGS = {"project": "coen424", "purpose": "canary-fixture"}


def clients(profile):
    session = boto3.Session(profile_name=profile, region_name=REGION)
    return session.client("lambda"), session.client("apigatewayv2"), session.client("sts")


def brand_favicon() -> bytes:
    """The brand's real favicon, fetched the same way the triage tool finds it."""
    page = requests.get(BRAND_URL, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
    soup = BeautifulSoup(page.text, "html.parser")
    href = next((link["href"] for link in soup.find_all("link", href=True)
                 if "icon" in " ".join(link.get("rel") or []).lower()), "/favicon.ico")
    icon = requests.get(urljoin(page.url, href), timeout=15, headers={"User-Agent": "Mozilla/5.0"})
    icon.raise_for_status()
    return icon.content


def build_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(HERE / "fixture_site.py", "fixture_site.py")
        archive.writestr("favicon.bin", brand_favicon())
    return buffer.getvalue()


def existing_apis(apigw):
    found = {}
    for page in apigw.get_paginator("get_apis").paginate():
        for api in page["Items"]:
            if api["Name"].startswith("coen424-fixture-"):
                found[api["Name"].removeprefix("coen424-fixture-")] = api
    return found


def create(profile):
    lam, apigw, sts = clients(profile)
    account = sts.get_caller_identity()["Account"]
    role = lam.get_function_configuration(FunctionName=ROLE_FROM_FUNCTION)["Role"]
    code = build_zip()

    try:
        lam.get_function(FunctionName=FUNCTION)
        lam.update_function_code(FunctionName=FUNCTION, ZipFile=code)
        lam.get_waiter("function_updated_v2").wait(FunctionName=FUNCTION)
        print(f"updated function {FUNCTION}")
    except lam.exceptions.ResourceNotFoundException:
        lam.create_function(FunctionName=FUNCTION, Runtime="python3.13", Role=role,
                            Handler="fixture_site.handler", Code={"ZipFile": code}, Timeout=5,
                            MemorySize=128, Tags=TAGS)
        lam.get_waiter("function_active_v2").wait(FunctionName=FUNCTION)
        print(f"created function {FUNCTION}")
    function_arn = lam.get_function_configuration(FunctionName=FUNCTION)["FunctionArn"]

    apis = existing_apis(apigw)
    fixtures = {}
    for kind in KINDS:
        api = apis.get(kind)
        if api is None:
            api = apigw.create_api(Name=f"coen424-fixture-{kind}", ProtocolType="HTTP",
                                   Target=function_arn, Tags=TAGS)
            print(f"created HTTP API for {kind}")
            try:
                lam.add_permission(FunctionName=FUNCTION, StatementId=f"apigw-{api['ApiId']}",
                                   Action="lambda:InvokeFunction", Principal="apigateway.amazonaws.com",
                                   SourceArn=f"arn:aws:execute-api:{REGION}:{account}:{api['ApiId']}/*/*")
            except lam.exceptions.ResourceConflictException:
                pass
        fixtures[kind] = {"api_id": api["ApiId"], "domain": api["ApiEndpoint"].removeprefix("https://")}

    lam.update_function_configuration(FunctionName=FUNCTION, Environment={"Variables": {
        "FIXTURES": json.dumps({v["api_id"]: k for k, v in fixtures.items()}), "BRAND_HOME": BRAND_URL}})
    lam.get_waiter("function_updated_v2").wait(FunctionName=FUNCTION)

    FIXTURE_FILE.write_text(json.dumps({"brand": "python.org", "fixtures": fixtures}, indent=2) + "\n")
    print(f"wrote {FIXTURE_FILE.name}")
    for kind, value in fixtures.items():
        print(f"  {kind:9} {value['domain']}")


def list_fixtures(profile):
    _, apigw, _ = clients(profile)
    for kind, api in existing_apis(apigw).items():
        print(f"  {kind:9} {api['ApiEndpoint']}")
    print(f"fixtures.json present: {FIXTURE_FILE.exists()}")


def destroy(profile):
    lam, apigw, _ = clients(profile)
    for kind, api in existing_apis(apigw).items():
        apigw.delete_api(ApiId=api["ApiId"])
        print(f"deleted HTTP API {kind}")
    try:
        lam.delete_function(FunctionName=FUNCTION)
        print(f"deleted function {FUNCTION}")
    except lam.exceptions.ResourceNotFoundException:
        pass
    FIXTURE_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("action", choices=["create", "list", "destroy"])
    parser.add_argument("--profile", default="coen424-deploy")
    args = parser.parse_args()
    {"create": create, "list": list_fixtures, "destroy": destroy}[args.action](args.profile)
