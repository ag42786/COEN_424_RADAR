"""Captain agent: triages one candidate domain for brand impersonation.

The model owns the decisions here - which tools to call, in what order, when a
signal is strong enough to stop, and how to weigh tools that disagree. The
deterministic v1 counterpart will run a fixed rule set over the same lookups.

triage_domain() returns a plain dict and writes nothing. The CLI entry point
below saves a markdown file; the Lambda handler stores the same data in
DynamoDB. Neither concern belongs inside the agent itself.
"""

import datetime as dt
import json
import sys
import time

import anthropic

import report
import secrets_loader
from tools import ALL_TOOLS, normalize_domain

secrets_loader.load()

MODEL = "claude-sonnet-5"
VERSION = "v2"

# Hard stop on runaway loops. Eight tools plus a verdict should never need more
# than this, and every extra iteration is billed.
MAX_ITERATIONS = 12

SYSTEM_PROMPT = """\
You triage domains that may be impersonating a brand, for a SOC team.

You are given a candidate domain and the legitimate brand domain it may be
imitating. Investigate the candidate with the available tools, then record a
verdict with submit_verdict.

submit_verdict is the last thing you do. Call it exactly once, and call no
tool after it - the triage ends there.

Spend tools in order of cost:
- check_registration, read_website, inspect_certificate and compare_to_brand
  are free and unmetered. On any domain that resolves, run them before
  reaching for anything else - there is no reason to be sparing with them.
- check_ip_reputation and check_domain_reputation are rate-limited. Use them
  when the free signals leave the picture unclear or already suggest risk.
- analyze_content drives a real browser against a limited daily quota. Reserve
  it for candidates that already look like an active threat.
- A domain that does not resolve is finished. Record a verdict and stop.

Judgement the tools cannot make for you:
- Recency outranks notoriety. A domain registered days ago, serving a
  credential form, that no vendor has flagged yet is usually more urgent than
  one dozens of vendors already flag - the flagged one is known and already
  being handled; the fresh one is not.
- Registration age and certificate age answer different questions, but read
  certificate age against certificate lifetime before drawing anything from
  it: most certificates run 90 days and rotate automatically, so a days-old
  certificate is usually just a renewal, not new infrastructure.
- Weigh copied assets over shared words. Two unrelated businesses can share a
  name; only one of them serves the other's favicon. A shared word is weak
  evidence of impersonation, a copied asset is strong evidence.
- A lookalike that merely redirects to the real brand site is a different
  problem (often defensive registration or affiliate abuse) from one hosting
  its own copy of the brand's login page.
- Unreachable is not innocent. Dormant infrastructure registered to resemble
  the brand is worth monitoring, not dismissing.
- If a tool is unavailable or rate-limited, say so in your evidence and lower
  your confidence. Never present a signal you did not actually obtain.

Be concrete. Every item of evidence must cite something a tool returned.
"""


def _block_field(block, name):
    """Read a field from a block that may be an SDK object or a plain dict."""
    if isinstance(block, dict):
        return block.get(name)
    return getattr(block, name, None)


def _flatten_result(content) -> str:
    """Tool result content is either a string or a list of content blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(_block_field(part, "text") or "" for part in content)
    return str(content)


def _collect_results(response) -> list[tuple[str, str, str, bool]]:
    """(tool_use_id, name-lookup-key placeholder, content, is_error) per tool_result.

    is_error matters specifically for submit_verdict: @beta_tool validates the
    model's arguments against the schema before your code runs, and a failed
    call still produces a normal-looking tool_use block. Without checking
    is_error, a rejected call's unvalidated arguments get accepted as the
    final verdict instead of being discarded so the model can retry.
    """
    collected = []
    for block in _block_field(response, "content") or []:
        if _block_field(block, "type") != "tool_result":
            continue
        collected.append(
            (
                _block_field(block, "tool_use_id"),
                _flatten_result(_block_field(block, "content")),
                bool(_block_field(block, "is_error")),
            )
        )
    return collected


def triage_domain(candidate: str, brand: str, *, client=None, quiet: bool = False) -> dict:
    """Triage one candidate domain.

    Returns a dict with the verdict, the tool trail, the rendered markdown, and
    the timing and token counts for the run. Writes nothing.
    """
    # Normalise once, here, so the prompt, the report and the stored record all
    # agree - the tools normalise internally anyway, and without this a URL
    # passed on the command line leaks into the title and the filename.
    candidate = normalize_domain(candidate)
    brand = normalize_domain(brand)

    client = client or anthropic.Anthropic()
    started = time.monotonic()

    runner = client.beta.messages.tool_runner(
        model=MODEL,
        max_tokens=8000,
        max_iterations=MAX_ITERATIONS,
        system=SYSTEM_PROMPT,
        # Summarised thinking makes the trace show *why* a tool was chosen,
        # not just which one - the evidence that v2 is deciding, not scripted.
        thinking={"type": "adaptive", "display": "summarized"},
        tools=ALL_TOOLS,
        messages=[
            {
                "role": "user",
                "content": (
                    f"Candidate domain: {candidate}\n"
                    f"Legitimate brand domain: {brand}\n\n"
                    "Investigate the candidate and record a verdict."
                ),
            }
        ],
    )

    trail: list[dict] = []
    raw_results: list[tuple[str, str]] = []
    id_to_name: dict[str, str] = {}
    # Proposed verdicts, keyed by tool_use_id, awaiting confirmation that the
    # call actually validated - see _collect_results' docstring.
    pending_verdicts: dict[str, dict] = {}
    verdict: dict | None = None
    error: str | None = None
    input_tokens = 0
    output_tokens = 0

    try:
        for message in runner:
            usage = getattr(message, "usage", None)
            if usage is not None:
                # Each turn resends the conversation, so summing across turns
                # gives total billed tokens rather than double counting.
                input_tokens += getattr(usage, "input_tokens", 0) or 0
                output_tokens += getattr(usage, "output_tokens", 0) or 0

            for block in message.content:
                if block.type != "tool_use":
                    continue
                id_to_name[block.id] = block.name
                trail.append({"name": block.name, "input": dict(block.input)})
                if block.name == "submit_verdict":
                    pending_verdicts[block.id] = dict(block.input)
                if not quiet:
                    print(f"  -> {block.name}({json.dumps(block.input)[:110]})")

            # The runner keeps tool results internally; this is the documented
            # way to see them (cached - the tools still execute only once).
            try:
                response = runner.generate_tool_call_response()
            except Exception:  # never let reporting break the run
                response = None
            if response is not None:
                for tool_use_id, content, is_error in _collect_results(response):
                    raw_results.append((id_to_name.get(tool_use_id, "unknown"), content))
                    if tool_use_id not in pending_verdicts:
                        continue
                    if is_error:
                        # Schema validation rejected this call - discard the
                        # unvalidated arguments and let the loop continue so
                        # the model can see the error and retry.
                        if not quiet:
                            print(f"  !! submit_verdict rejected: {content[:200]}")
                        pending_verdicts.pop(tool_use_id, None)
                    else:
                        verdict = pending_verdicts.pop(tool_use_id)

            # The verdict is the terminal step, so stop here once one is
            # confirmed, rather than trusting the model to stop on its own.
            # Left to itself it sometimes re-records the same verdict until
            # the iteration cap, and every repeat is a full round-trip with
            # the whole conversation resent.
            if verdict is not None:
                break
    except anthropic.APIError as exc:
        error = f"{type(exc).__name__}: {exc}"
        if not quiet:
            print(f"  !! {error}")

    return {
        "domain": candidate,
        "brand": brand,
        "version": VERSION,
        "verdict": verdict,
        "trail": trail,
        "raw_results": raw_results,
        "markdown": report.render(candidate, brand, verdict, trail, raw_results, error),
        # Kept in the result (and so the stored record) rather than the report,
        # for the per-model cost breakdown.
        "model": MODEL,
        "assessed_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "duration_ms": int((time.monotonic() - started) * 1000),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "error": error,
    }


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("usage: python agent.py <candidate-domain> <brand-domain>")
        print("example: python agent.py example-login.com example.com")
        raise SystemExit(1)

    outcome = triage_domain(sys.argv[1], sys.argv[2])
    path = report.write_markdown(outcome["markdown"], outcome["domain"])
    tier = (outcome["verdict"] or {}).get("risk_tier", "no verdict")
    print(
        f"\n{tier} - {outcome['duration_ms']}ms, "
        f"{outcome['input_tokens']}+{outcome['output_tokens']} tokens"
    )
    print(f"report: {path}")
