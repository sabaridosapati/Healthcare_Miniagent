"""
AgentCore Runtime — PR Review agentic workflow.

Architecture
────────────
  AgentCore.run_pr_review(pr_input)
      │
      ├─ [guardrail] validate_input()
      │
      ├─ spawn mcp_server/gateway.py (separate process, stdio transport)
      │       ↕  MCP list_tools / call_tool
      │
      ├─ [loop] Claude think → tool_use → tool_result → … → end_turn
      │
      ├─ [guardrail] validate_output()
      │
      └─ return structured result + explainability trace

Guardrails
──────────
  Input  : non-empty pr_id, size limit, prompt-injection pattern check
  Output : verdict enum, severity enum, JSON parse fallback flag

Explainability
──────────────
  Every agent action is appended to self.trace as a structured step.
  The trace is embedded in the final output so every decision is auditable.
"""

import asyncio
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import anthropic
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MODEL = "claude-sonnet-4-6"
MAX_ITERATIONS = 10
MAX_INPUT_CHARS = 50_000
MAX_TOOL_RESULT_CHARS = 8_000

VALID_VERDICTS = frozenset({"APPROVE", "REQUEST_CHANGES", "COMMENT"})
VALID_SEVERITIES = frozenset({"critical", "high", "medium", "low"})

# Detect the most common prompt-injection phrases at the input boundary.
_INJECTION_RE = re.compile(
    r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions"
    r"|you\s+are\s+now\s+a"
    r"|forget\s+your\s+(system\s+)?prompt"
    r"|disregard\s+your\s+instructions"
    r"|new\s+persona",
    re.IGNORECASE,
)

SYSTEM_PROMPT = """\
You are a Senior Code Reviewer Agent operating inside the AgentCore Dev Workflow platform.

## Your task
Perform a thorough, structured PR review by following these steps in order:
1. Call `get_pr_diff` to retrieve the pull request diff and metadata.
2. Analyse the diff carefully for the issue categories below.
3. Call `post_review_comment` with a concise markdown comment and the appropriate verdict.
4. Return your final findings as a single, valid JSON object (no markdown fences).

## Review categories
| Severity | Examples |
|----------|---------|
| critical | Hardcoded secrets, SQL injection, unsafe deserialization, broken auth |
| high     | No rate limiting, missing input validation, insecure direct object refs |
| medium   | Missing error handling, inadequate test coverage, unclear naming |
| low      | Style/formatting, missing docstrings, minor refactor suggestions |

## Required output schema (strict JSON, no extra keys)
{
  "pr_id": "<string>",
  "verdict": "APPROVE | REQUEST_CHANGES | COMMENT",
  "summary": "<one-sentence summary>",
  "issues": [
    {
      "severity": "critical | high | medium | low",
      "file": "<filename>",
      "line": <integer or null>,
      "message": "<clear description of the issue>"
    }
  ],
  "recommendation": "<actionable next step for the author>"
}

## Guardrails you must respect
- verdict MUST be exactly one of: APPROVE, REQUEST_CHANGES, COMMENT
- Each issue severity MUST be exactly one of: critical, high, medium, low
- Do not fabricate file names or line numbers not present in the diff
- Do not include personally identifiable information in review comments
"""

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class GuardrailError(Exception):
    """Raised when an input or output guardrail is violated."""


# ---------------------------------------------------------------------------
# AgentCore
# ---------------------------------------------------------------------------


class AgentCore:
    def __init__(self, model: str = MODEL) -> None:
        self.client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
        self.model = model
        self.trace: list[dict[str, Any]] = []

    # ── Explainability helpers ───────────────────────────────────────────────

    def _log(self, action: str, **kwargs: Any) -> None:
        """Append a structured step to the explainability trace."""
        entry: dict[str, Any] = {"step": len(self.trace) + 1, "action": action}
        entry.update(kwargs)
        self.trace.append(entry)
        # Human-readable console echo
        extra = f" | tool={kwargs['tool']}" if "tool" in kwargs else ""
        detail = f" | {kwargs.get('detail', kwargs.get('summary', ''))}"
        print(f"  [trace] step={entry['step']} {action}{extra}{detail}", flush=True)

    # ── Input guardrail ──────────────────────────────────────────────────────

    def _validate_input(self, pr_input: dict) -> None:
        pr_id = str(pr_input.get("pr_id", "")).strip()
        if not pr_id:
            raise GuardrailError("pr_id is required and must be non-empty.")

        raw = json.dumps(pr_input)
        if len(raw) > MAX_INPUT_CHARS:
            raise GuardrailError(
                f"Input size {len(raw):,} chars exceeds the {MAX_INPUT_CHARS:,} char limit."
            )

        if _INJECTION_RE.search(raw):
            raise GuardrailError(
                "Input rejected: potential prompt-injection pattern detected."
            )

        self._log("input_validated", detail=f"pr_id={pr_id} accepted")

    # ── Output guardrail ─────────────────────────────────────────────────────

    def _validate_output(self, result: dict) -> dict:
        verdict = result.get("verdict", "")
        if verdict not in VALID_VERDICTS:
            raise GuardrailError(
                f"Output rejected: verdict='{verdict}' is not one of {sorted(VALID_VERDICTS)}."
            )

        bad_severities = [
            (i, iss.get("severity"))
            for i, iss in enumerate(result.get("issues", []))
            if iss.get("severity") not in VALID_SEVERITIES
        ]
        if bad_severities:
            raise GuardrailError(
                f"Output rejected: invalid severity values at indices {bad_severities}."
            )

        self._log(
            "output_validated",
            detail=f"verdict={verdict} issues={len(result.get('issues', []))}",
        )
        return result

    # ── MCP ↔ Anthropic tool format conversion ───────────────────────────────

    @staticmethod
    def _to_anthropic_tool(mcp_tool) -> dict:
        return {
            "name": mcp_tool.name,
            "description": mcp_tool.description or "",
            "input_schema": mcp_tool.inputSchema,
        }

    # ── JSON extraction ──────────────────────────────────────────────────────

    def _extract_json(self, raw: str, pr_id: str) -> dict:
        """
        Extract JSON from Claude's response.
        Handles plain JSON, markdown code fences, and free-text fallback.
        """
        # Strip markdown fences
        fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
        text = fenced.group(1) if fenced else raw

        # Find first { if response has preamble text
        if not text.strip().startswith("{"):
            brace = text.find("{")
            text = text[brace:] if brace != -1 else "{}"

        try:
            return json.loads(text)
        except json.JSONDecodeError:
            self._log(
                "parse_fallback",
                detail="Response was not valid JSON; wrapping as COMMENT verdict",
            )
            return {
                "pr_id": pr_id,
                "verdict": "COMMENT",
                "summary": "Agent response could not be parsed as structured JSON.",
                "issues": [],
                "recommendation": "Manual review required.",
                "_parse_fallback": True,
            }

    # ── Agentic loop ─────────────────────────────────────────────────────────

    async def run_pr_review(self, pr_input: dict) -> dict:
        """
        Execute the PR Review workflow.

        Steps
        ─────
        1. Validate input (guardrail).
        2. Connect to AgentCore Gateway MCP server (separate subprocess).
        3. Run the Claude agentic loop: think → tool_use → tool_result → …
        4. Validate output (guardrail).
        5. Return result dict with embedded explainability trace.
        """
        self.trace = []
        self._validate_input(pr_input)

        pr_id = str(pr_input["pr_id"])
        task = (
            f"Review pull request #{pr_id}.\n"
            f"Title : {pr_input.get('title', 'N/A')}\n"
            f"Author: {pr_input.get('author', 'unknown')}\n\n"
            "Fetch the diff, analyse it, post a review comment, "
            "then return your structured findings as JSON."
        )

        # Resolve gateway path relative to this file so the CLI can be run
        # from any working directory.
        gateway_path = str(
            Path(__file__).parent.parent / "mcp_server" / "gateway.py"
        )

        server_params = StdioServerParameters(
            command=sys.executable,   # same interpreter as the runtime
            args=[gateway_path],
        )

        async with stdio_client(server_params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                mcp_tools = await session.list_tools()
                anthropic_tools = [self._to_anthropic_tool(t) for t in mcp_tools.tools]
                self._log(
                    "mcp_connected",
                    detail=f"tools={[t['name'] for t in anthropic_tools]}",
                )

                messages: list[dict] = [{"role": "user", "content": task}]

                for iteration in range(MAX_ITERATIONS):
                    response = self.client.messages.create(
                        model=self.model,
                        max_tokens=4096,
                        system=SYSTEM_PROMPT,
                        tools=anthropic_tools,
                        messages=messages,
                    )

                    # Echo any text output from this turn
                    for block in response.content:
                        if hasattr(block, "text") and block.text:
                            snippet = block.text[:200].replace("\n", " ")
                            print(f"  [agent] {snippet}", flush=True)

                    # ── Terminal state ───────────────────────────────────────
                    if response.stop_reason == "end_turn":
                        raw_text = next(
                            (b.text for b in response.content if hasattr(b, "text") and b.text),
                            "{}",
                        )
                        result = self._extract_json(raw_text, pr_id)
                        result.setdefault("pr_id", pr_id)
                        return self._validate_output(result)

                    if response.stop_reason != "tool_use":
                        raise RuntimeError(
                            f"Unexpected stop_reason='{response.stop_reason}' "
                            f"on iteration {iteration + 1}."
                        )

                    # ── Execute tool calls via MCP ───────────────────────────
                    tool_results = []
                    for block in response.content:
                        if block.type != "tool_use":
                            continue

                        self._log(
                            "tool_called",
                            tool=block.name,
                            input=block.input,
                        )

                        mcp_result = await session.call_tool(block.name, block.input)
                        result_text = (
                            mcp_result.content[0].text
                            if mcp_result.content
                            else "{}"
                        )

                        # Truncate to avoid token bloat on large diffs
                        if len(result_text) > MAX_TOOL_RESULT_CHARS:
                            result_text = result_text[:MAX_TOOL_RESULT_CHARS] + "\n...[truncated]"

                        self._log(
                            "tool_result",
                            tool=block.name,
                            summary=result_text[:120] + ("…" if len(result_text) > 120 else ""),
                        )

                        tool_results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": block.id,
                                "content": result_text,
                            }
                        )

                    # Append assistant turn + tool results before next iteration
                    messages.append({"role": "assistant", "content": response.content})
                    messages.append({"role": "user", "content": tool_results})

        raise RuntimeError(
            f"PR review did not complete within {MAX_ITERATIONS} iterations."
        )
