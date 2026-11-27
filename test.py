"""Run agent.py locally, then display the report it just wrote.

    python test.py                              # avianca.com.ar vs avianca.com
    python test.py <candidate> <brand>          # any other pair

A local run writes straight to reports/ and never touches DynamoDB - only the
Lambda path does that (see Notes/agent-design.md). So "fetch the result" here
just means reading back the file agent.py already wrote, not querying AWS.
"""

import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent

REPORT_LINE = re.compile(r"^report:\s*(.+)$", re.MULTILINE)


def run_agent(candidate: str, brand: str) -> Path | None:
    """Run agent.py as a subprocess, streaming its output live, and return
    the report path it printed."""
    process = subprocess.run(
        [sys.executable, str(REPO_ROOT / "agent.py"), candidate, brand],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )

    # Stream both streams through so you see the live tool trail, same as
    # running agent.py directly - test.py only adds the display step after.
    print(process.stdout, end="")
    if process.stderr:
        print(process.stderr, end="", file=sys.stderr)

    if process.returncode != 0:
        print(f"\nagent.py exited with code {process.returncode} - no report to show.")
        return None

    match = REPORT_LINE.search(process.stdout)
    if not match:
        print("\nagent.py finished but no 'report: <path>' line was found in its output.")
        return None

    return Path(match.group(1).strip())


def main() -> int:
    if len(sys.argv) == 1:
        candidate, brand = "avianca.com.ar", "avianca.com"
    elif len(sys.argv) == 3:
        candidate, brand = sys.argv[1], sys.argv[2]
    else:
        print("usage: python test.py [<candidate-domain> <brand-domain>]")
        return 1

    report_path = run_agent(candidate, brand)
    if report_path is None:
        return 1
    if not report_path.exists():
        print(f"\nagent.py reported a path that doesn't exist: {report_path}")
        return 1

    print(f"\n{'=' * 70}")
    print(f"  {report_path}")
    print(f"{'=' * 70}\n")
    print(report_path.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
