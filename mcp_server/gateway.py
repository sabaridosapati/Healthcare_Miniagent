#!/usr/bin/env python3
"""
AgentCore Gateway — MCP server (stdio transport).

Exposes two stub tools:
  • get_pr_diff           → returns PR metadata + diff hunks
  • post_review_comment   → records a review comment and verdict

Run standalone:
    python mcp_server/gateway.py

The AgentCore Runtime spawns this as a subprocess and communicates
over stdin/stdout using the Model Context Protocol.
"""

import asyncio
import json
from datetime import datetime, timezone

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

# ---------------------------------------------------------------------------
# Stub data — replace with real GitHub / GitLab API calls in production
# ---------------------------------------------------------------------------

_STUB_DIFFS: dict[str, dict] = {
    "default": {
        "pr_id": "42",
        "title": "Add user authentication middleware",
        "author": "dev@example.com",
        "base_branch": "main",
        "head_branch": "feature/auth-middleware",
        "files_changed": 3,
        "additions": 47,
        "deletions": 12,
        "diff": (
            "diff --git a/auth.py b/auth.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/auth.py\n"
            "@@ -0,0 +1,21 @@\n"
            "+import jwt\n"
            "+import hashlib\n"
            "+from flask import request, jsonify\n"
            "+\n"
            "+SECRET_KEY = \"hardcoded-secret-abc123\"  # FIXME\n"
            "+\n"
            "+def verify_token(token):\n"
            "+    try:\n"
            "+        payload = jwt.decode(token, SECRET_KEY, algorithms=[\"HS256\"])\n"
            "+        return payload\n"
            "+    except jwt.ExpiredSignatureError:\n"
            "+        return None\n"
            "+\n"
            "+def login(username, password):\n"
            "+    # No rate limiting on this endpoint\n"
            "+    pwd_hash = hashlib.md5(password.encode()).hexdigest()\n"
            "+    user = db.query(f\"SELECT * FROM users WHERE username='{username}'\")\n"
            "+    if user and user.password == pwd_hash:\n"
            "+        return jwt.encode({\"user\": username}, SECRET_KEY)\n"
            "+    return None\n"
            "\n"
            "diff --git a/middleware.py b/middleware.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/middleware.py\n"
            "@@ -0,0 +1,16 @@\n"
            "+from functools import wraps\n"
            "+from flask import request, g\n"
            "+from auth import verify_token\n"
            "+\n"
            "+def require_auth(f):\n"
            "+    @wraps(f)\n"
            "+    def decorated(*args, **kwargs):\n"
            "+        token = request.headers.get('Authorization', '').replace('Bearer ', '')\n"
            "+        if not token:\n"
            "+            return {\"error\": \"Unauthorized\"}, 401\n"
            "+        payload = verify_token(token)\n"
            "+        if payload is None:\n"
            "+            return {\"error\": \"Invalid token\"}, 401\n"
            "+        g.user = payload\n"
            "+        return f(*args, **kwargs)\n"
            "+    return decorated\n"
            "\n"
            "diff --git a/tests/test_auth.py b/tests/test_auth.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/tests/test_auth.py\n"
            "@@ -0,0 +1,4 @@\n"
            "+# Tests incomplete — only placeholder exists\n"
            "+def test_placeholder():\n"
            "+    pass\n"
        ),
    }
}

# In-memory store for posted comments (stub)
_posted_comments: list[dict] = []

# ---------------------------------------------------------------------------
# MCP server setup
# ---------------------------------------------------------------------------

app = Server("agentcore-gateway")


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="get_pr_diff",
            description=(
                "Fetch the diff and metadata for a pull request. "
                "Returns changed files, line counts, and full diff hunks."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "pr_id": {
                        "type": "string",
                        "description": "Pull request ID or number (e.g. '42')",
                    }
                },
                "required": ["pr_id"],
            },
        ),
        types.Tool(
            name="post_review_comment",
            description=(
                "Post a structured code review comment on a pull request. "
                "Verdict must be APPROVE, REQUEST_CHANGES, or COMMENT."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "pr_id": {
                        "type": "string",
                        "description": "Pull request ID or number",
                    },
                    "comment": {
                        "type": "string",
                        "description": "Full review comment body (markdown supported)",
                    },
                    "verdict": {
                        "type": "string",
                        "enum": ["APPROVE", "REQUEST_CHANGES", "COMMENT"],
                        "description": "Review verdict",
                    },
                },
                "required": ["pr_id", "comment", "verdict"],
            },
        ),
    ]


@app.call_tool()
async def call_tool(
    name: str, arguments: dict
) -> list[types.TextContent | types.ImageContent | types.EmbeddedResource]:

    if name == "get_pr_diff":
        pr_id = str(arguments.get("pr_id", "")).strip()
        if not pr_id:
            return [_text({"error": "pr_id is required"})]
        data = dict(_STUB_DIFFS.get(pr_id, _STUB_DIFFS["default"]))
        data["pr_id"] = pr_id
        return [_text(data)]

    if name == "post_review_comment":
        pr_id = str(arguments.get("pr_id", "")).strip()
        comment = str(arguments.get("comment", "")).strip()
        verdict = str(arguments.get("verdict", "")).strip().upper()

        if verdict not in {"APPROVE", "REQUEST_CHANGES", "COMMENT"}:
            return [_text({"error": f"Invalid verdict '{verdict}'."})]
        if not comment:
            return [_text({"error": "comment must not be empty"})]

        entry = {
            "comment_id": f"rc_{len(_posted_comments) + 1:03d}",
            "pr_id": pr_id,
            "verdict": verdict,
            "comment_preview": comment[:120] + ("..." if len(comment) > 120 else ""),
            "posted_at": datetime.now(timezone.utc).isoformat(),
            "status": "posted",
        }
        _posted_comments.append(entry)
        return [_text(entry)]

    return [_text({"error": f"Unknown tool: {name}"})]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _text(data: dict) -> types.TextContent:
    return types.TextContent(type="text", text=json.dumps(data, indent=2))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await app.run(
            read_stream,
            write_stream,
            app.create_initialization_options(),
        )


if __name__ == "__main__":
    asyncio.run(main())
