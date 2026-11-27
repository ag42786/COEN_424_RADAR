"""Shared helpers for the triage tools.

Two rules every tool in this package follows:

1. Never raise. The tool runner feeds whatever a tool returns straight back to
   Claude, so an exception escaping a tool kills the agent loop. A structured
   failure instead lets the model note the missing signal and keep reasoning.
2. Always return a JSON string carrying a "status" the model can branch on:
   ok | unavailable | rate_limited | error.
"""

import json
import os
from typing import Any

import dns.exception
import dns.resolver

# (connect, read) seconds. Every call here runs inside a request path, so
# nothing is allowed to hang indefinitely.
HTTP_TIMEOUT = (5, 15)

# Identifies us honestly to the APIs we query.
API_USER_AGENT = "COEN424-brand-triage/0.1 (student course project)"

# Resolve against pinned public resolvers rather than the machine's own list.
# Windows hands dnspython every nameserver from every adapter, stale VPN and
# virtual-adapter entries included; one dead server at the front of that list
# makes every query time out before a working one is tried. Pinning also keeps
# behaviour identical between a laptop and Lambda. Override with DNS_RESOLVERS
# (comma-separated) if this ever runs somewhere public DNS is blocked.
_DEFAULT_RESOLVERS = ["1.1.1.1", "8.8.8.8", "9.9.9.9"]

_resolver = dns.resolver.Resolver(configure=False)
_resolver.nameservers = [
    server.strip() for server in os.environ.get("DNS_RESOLVERS", "").split(",") if server.strip()
] or _DEFAULT_RESOLVERS
# Short per-server timeout under a longer overall lifetime, so an unreachable
# resolver costs one timeout and rotates rather than consuming the whole budget.
_resolver.timeout = 2.0
_resolver.lifetime = 6.0


def ok(**data: Any) -> str:
    return json.dumps({"status": "ok", **data}, default=str)


def problem(status: str, reason: str, **data: Any) -> str:
    return json.dumps({"status": status, "reason": reason, **data}, default=str)


def api_key(env_var: str) -> str | None:
    """Read an API key from the environment, treating blank as absent."""
    return os.environ.get(env_var, "").strip() or None


def normalize_domain(domain: str) -> str:
    """Reduce whatever was passed to a bare hostname.

    The model sometimes passes a full URL even when the schema asks for a
    domain; normalizing at the boundary is cheaper than a retry round-trip.
    """
    value = domain.strip().lower()
    for prefix in ("https://", "http://"):
        if value.startswith(prefix):
            value = value[len(prefix) :]
    value = value.split("/", 1)[0].split("?", 1)[0]
    if value.startswith("www."):
        value = value[4:]
    return value.rstrip(".")


def resolve_records(domain: str, rdtype: str) -> tuple[list[str], str | None]:
    """Resolve one DNS record type.

    Returns (records, failure_reason). A missing record of this type is not a
    failure - it returns ([], None), since the domain itself may still exist.
    """
    try:
        answers = _resolver.resolve(domain, rdtype)
    except dns.resolver.NXDOMAIN:
        return [], "nxdomain"
    except dns.resolver.NoAnswer:
        return [], None
    except dns.resolver.NoNameservers:
        return [], "no_nameservers"
    except dns.exception.Timeout:
        return [], "timeout"
    except Exception as exc:  # the resolver surfaces a wide range of errors
        return [], f"{type(exc).__name__}: {exc}"
    return [answer.to_text().rstrip(".") for answer in answers], None
