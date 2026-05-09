#!/usr/bin/env python3
"""
AgentCore — PR Review Workflow CLI

Usage
─────
  # Review using examples/input.json (default)
  python main.py

  # Review a specific PR number
  python main.py --pr-id 42

  # Review with a custom title/author and save output to a custom path
  python main.py --pr-id 99 --title "Fix login bug" --author "alice@example.com" --output results/pr99.json
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

from runtime.agent import AgentCore, GuardrailError

load_dotenv()

EXAMPLES_DIR = Path(__file__).parent / "examples"


# ---------------------------------------------------------------------------
# Input loading
# ---------------------------------------------------------------------------


def _build_input(args: argparse.Namespace) -> dict:
    if args.pr_id:
        return {
            "workflow": "pr_review",
            "pr_id": args.pr_id,
            "title": args.title or "CLI-triggered review",
            "author": args.author or "cli-user",
        }

    input_path = EXAMPLES_DIR / "input.json"
    if not input_path.exists():
        print(
            f"[error] No --pr-id supplied and {input_path} does not exist.",
            file=sys.stderr,
        )
        sys.exit(1)
    return json.loads(input_path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


async def run(args: argparse.Namespace) -> None:
    pr_input = _build_input(args)

    print(f"\n{'═' * 60}")
    print(f"  AgentCore — PR Review Workflow")
    print(f"  PR #{pr_input['pr_id']}  |  {pr_input.get('title', '')}")
    print(f"  Author: {pr_input.get('author', 'unknown')}")
    print(f"{'═' * 60}\n")

    agent = AgentCore()

    try:
        result = await agent.run_pr_review(pr_input)
    except GuardrailError as exc:
        print(f"\n[GUARDRAIL BLOCKED] {exc}", file=sys.stderr)
        sys.exit(1)

    # Attach guardrail metadata and the full explainability trace
    parse_fallback = result.pop("_parse_fallback", False)
    result["guardrails"] = {
        "input_valid": True,
        "output_valid": True,
        "parse_fallback": parse_fallback,
    }
    result["trace"] = agent.trace

    # Write output
    out_path = Path(args.output) if args.output else EXAMPLES_DIR / "output.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2), encoding="utf-8")

    # Summary banner
    issue_counts: dict[str, int] = {}
    for iss in result.get("issues", []):
        sev = iss.get("severity", "unknown")
        issue_counts[sev] = issue_counts.get(sev, 0) + 1

    print(f"\n{'═' * 60}")
    print(f"  Verdict  : {result['verdict']}")
    print(f"  Summary  : {result.get('summary', '')}")
    print(f"  Issues   : {issue_counts}")
    print(f"  Steps    : {len(agent.trace)} trace steps recorded")
    print(f"  Output   : {out_path}")
    print(f"{'═' * 60}\n")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="AgentCore — AI-driven PR Review mini agent",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--pr-id", metavar="ID", help="PR number to review")
    parser.add_argument("--title", help="PR title (used with --pr-id)")
    parser.add_argument("--author", help="PR author email (used with --pr-id)")
    parser.add_argument("--output", metavar="FILE", help="Output JSON file path")
    args = parser.parse_args()

    asyncio.run(run(args))


if __name__ == "__main__":
    main()
