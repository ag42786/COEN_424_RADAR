"""Load credentials into os.environ, from the right place for the environment.

Locally that means .env; in Lambda it means SSM Parameter Store. Either way the
result is the same environment variables, so nothing in tools/ or agent.py has
to know which one it is - they just read os.environ as they always did.

Call load() at import time so the SSM round-trip happens once per cold start
rather than once per request.
"""

import os
from pathlib import Path

PARAMETER_PREFIX = "/coen424/"

# Anchored to this file rather than left to load_dotenv()'s default search,
# which walks up from the *calling* module's directory - so importing this
# package from anywhere but the repo root would silently find no .env.
DOTENV_PATH = Path(__file__).resolve().parent / ".env"

_loaded = False


def running_in_lambda() -> bool:
    """AWS sets this variable in every Lambda runtime; nothing else does."""
    return bool(os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))


def _load_from_parameter_store() -> list[str]:
    import boto3

    client = boto3.client("ssm")
    loaded: list[str] = []
    next_token = None

    while True:
        kwargs = {
            "Path": PARAMETER_PREFIX,
            "WithDecryption": True,
            "Recursive": True,
        }
        if next_token:
            kwargs["NextToken"] = next_token

        page = client.get_parameters_by_path(**kwargs)
        for parameter in page.get("Parameters", []):
            # The leaf name is deliberately identical to the env var, so
            # /coen424/ANTHROPIC_API_KEY becomes ANTHROPIC_API_KEY.
            name = parameter["Name"].rsplit("/", 1)[-1]
            os.environ[name] = parameter["Value"]
            loaded.append(name)

        next_token = page.get("NextToken")
        if not next_token:
            return loaded


def load() -> list[str]:
    """Populate os.environ. Idempotent - safe to call from several modules."""
    global _loaded
    if _loaded:
        return []
    _loaded = True

    if running_in_lambda():
        # Let a failure here surface immediately. Running on with no key
        # produces a far more confusing error later, at the model call.
        return _load_from_parameter_store()

    from dotenv import load_dotenv

    load_dotenv(DOTENV_PATH)
    return [
        name
        for name in (
            "ANTHROPIC_API_KEY",
            "VIRUSTOTAL_API_KEY",
            "URLSCAN_API_KEY",
            "IPINFO_TOKEN",
        )
        if os.environ.get(name)
    ]
