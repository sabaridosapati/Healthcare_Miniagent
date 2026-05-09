# AgentCore — PR Review Workflow

A mini agentic AI system that automates pull request reviews.  
The **AgentCore Runtime** drives a Claude-powered agentic loop;  
the **AgentCore Gateway** is a separate MCP server exposing two stub tools.

---

## Architecture

```
main.py  (CLI)
    │
    └─► AgentCore Runtime  (runtime/agent.py)
              │
              │  MCP stdio transport
              │  (subprocess)
              └─► AgentCore Gateway  (mcp_server/gateway.py)
                        ├── Tool: get_pr_diff
                        └── Tool: post_review_comment
```

### Agentic loop (Think → Act → Observe → Repeat)

```
Turn 1  Claude decides to call get_pr_diff(pr_id)
Turn 2  Gateway returns diff + metadata
Turn 3  Claude analyses the diff, calls post_review_comment(pr_id, comment, verdict)
Turn 4  Gateway records the comment, returns confirmation
Turn 5  Claude returns structured JSON findings  →  end_turn
```

### Guardrails

| Layer  | Check |
|--------|-------|
| Input  | `pr_id` non-empty, size ≤ 50 000 chars, prompt-injection pattern scan |
| Output | `verdict` ∈ {APPROVE, REQUEST_CHANGES, COMMENT}, `severity` ∈ {critical, high, medium, low}, JSON parse fallback flag |

### Explainability

Every action is appended to a structured `trace` array in the output:

```json
{ "step": 3, "action": "tool_called", "tool": "get_pr_diff", "input": {"pr_id": "42"} }
```

---

## Project layout

```
Assign1/
├── Agentcore/              ← Python virtual environment
├── mcp_server/
│   ├── __init__.py
│   └── gateway.py          ← Standalone MCP server (stdio transport)
├── runtime/
│   ├── __init__.py
│   └── agent.py            ← AgentCore class + agentic loop
├── examples/
│   ├── input.json          ← Sample PR review request
│   └── output.json         ← Expected structured output
├── main.py                 ← CLI entry point
├── requirements.txt
├── .env                    ← API key (never commit this)
├── .env.example            ← Template — commit this
└── README.md
```

---

## Setup

### 1. Activate the virtual environment

```bash
# Windows (PowerShell)
.\Agentcore\Scripts\Activate.ps1

# macOS / Linux
source Agentcore/bin/activate
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure the API key

Copy `.env.example` to `.env` and replace the placeholder:

```bash
cp .env.example .env
```

Edit `.env`:

```
ANTHROPIC_API_KEY=sk-ant-...your-real-key-here...
```

---

## Run

### Default run (uses `examples/input.json`)

```bash
python main.py
```

### Review a specific PR by ID

```bash
python main.py --pr-id 42
```

### Review with full metadata

```bash
python main.py --pr-id 99 --title "Fix login bug" --author "alice@example.com"
```

### Save output to a custom path

```bash
python main.py --pr-id 42 --output results/pr42_review.json
```

### Help

```bash
python main.py --help
```

---

## Invoke the MCP server directly (for testing)

The gateway can be started as a standalone process.  
Connect any MCP-compatible client via stdin/stdout:

```bash
python mcp_server/gateway.py
```

Send a JSON-RPC `tools/list` request to verify both tools are registered:

```json
{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}
```

---

## Example output

```
════════════════════════════════════════════════════════════
  AgentCore — PR Review Workflow
  PR #42  |  Add user authentication middleware
  Author: dev@example.com
════════════════════════════════════════════════════════════

  [trace] step=1 input_validated | pr_id=42 accepted
  [trace] step=2 mcp_connected | tools=['get_pr_diff', 'post_review_comment']
  [agent] I'll start by fetching the diff for PR #42...
  [trace] step=3 tool_called | tool=get_pr_diff | {'pr_id': '42'}
  [trace] step=4 tool_result | tool=get_pr_diff | {"pr_id": "42", "title": "Add user…
  [agent] I found several critical security issues. Posting the review...
  [trace] step=5 tool_called | tool=post_review_comment | {'pr_id': '42', ...}
  [trace] step=6 tool_result | tool=post_review_comment | {"comment_id": "rc_001"…
  [trace] step=7 output_validated | verdict=REQUEST_CHANGES issues=6

════════════════════════════════════════════════════════════
  Verdict  : REQUEST_CHANGES
  Summary  : PR introduces critical security vulnerabilities…
  Issues   : {'critical': 3, 'high': 1, 'medium': 1, 'low': 1}
  Steps    : 7 trace steps recorded
  Output   : examples/output.json
════════════════════════════════════════════════════════════
```

---

## Input / Output schema

### `examples/input.json`

```json
{
  "workflow": "pr_review",
  "pr_id": "42",
  "title": "Add user authentication middleware",
  "author": "dev@example.com"
}
```

### `examples/output.json` (key fields)

```json
{
  "pr_id": "42",
  "verdict": "REQUEST_CHANGES",
  "summary": "...",
  "issues": [
    { "severity": "critical", "file": "auth.py", "line": 5, "message": "..." }
  ],
  "recommendation": "...",
  "guardrails": { "input_valid": true, "output_valid": true, "parse_fallback": false },
  "trace": [ ... ]
}
```

---

## MCP Tools reference

### `get_pr_diff`

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `pr_id` | string | yes | PR number (e.g. `"42"`) |

Returns: PR metadata + full diff hunks.

### `post_review_comment`

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `pr_id` | string | yes | PR number |
| `comment` | string | yes | Review body (markdown) |
| `verdict` | string | yes | `APPROVE` / `REQUEST_CHANGES` / `COMMENT` |

Returns: `{ comment_id, pr_id, verdict, posted_at, status }`.

---

## Extending to production

| Stub | Production replacement |
|------|----------------------|
| `get_pr_diff` stub data | GitHub REST API `GET /repos/{owner}/{repo}/pulls/{pull_number}` |
| `post_review_comment` log | GitHub REST API `POST /repos/{owner}/{repo}/pulls/{pull_number}/reviews` |
| In-process MCP | Deploy `mcp_server/gateway.py` as an HTTP/SSE MCP server behind your internal platform |

---

## Tradeoffs & shortcuts taken

### stdio MCP transport instead of HTTP/SSE
The gateway runs as a subprocess connected over stdin/stdout.  
**Why:** Zero infrastructure overhead — no port binding, no auth, no server lifecycle to manage for a mini agent.  
**Tradeoff:** One gateway process per agent run. A production deployment would use an HTTP/SSE MCP server so multiple agent instances share a single gateway, and the gateway can be deployed independently behind your internal platform.

### Stub tool data instead of live GitHub API
`get_pr_diff` returns hardcoded diff data; `post_review_comment` writes to an in-memory list.  
**Why:** Keeps the demo self-contained — no GitHub token required, reproducible output every run.  
**Tradeoff:** The diff is static, so the agent always sees the same PR. In production, swap the stub bodies for `httpx` calls to the GitHub / GitLab REST API.

### Single-file MCP server
Both tools live in one `gateway.py` file rather than a package with separate handler modules.  
**Why:** Minimises file count for a mini agent; the tool logic is simple enough that splitting adds no clarity.  
**Tradeoff:** As the tool catalogue grows (e.g. `get_ci_status`, `trigger_pipeline`, `lint_code`) this file should be split into a proper package with one module per tool group.

### Regex-based prompt-injection guard
Input is scanned for a small set of known injection phrases using a compiled regex.  
**Why:** Fast, zero-dependency, covers the most common attack patterns.  
**Tradeoff:** Not exhaustive — adversarial inputs with typos or encoding tricks can bypass it. A production system should layer this with a dedicated prompt-injection classifier or a moderation API call.

### JSON parse fallback instead of structured output forcing
If Claude returns free-form text the runtime wraps it and sets `parse_fallback: true` rather than failing hard.  
**Why:** Degrades gracefully; the caller can still see Claude's reasoning even when the schema contract breaks.  
**Tradeoff:** A downstream consumer that only reads the structured fields may silently get an empty `issues` array. For production, use Claude's native JSON mode or a Pydantic model to enforce the schema strictly and surface parse failures as errors.

### `sys.executable` to locate the gateway
The runtime spawns the gateway with the same Python interpreter that is running it.  
**Why:** Works correctly inside any virtual environment without the caller needing to know the venv path.  
**Tradeoff:** Assumes the gateway's dependencies (`mcp`) are installed in the same environment as the runtime. In a containerised deployment each component would have its own image/venv and the command would be an absolute path or a service URL.
