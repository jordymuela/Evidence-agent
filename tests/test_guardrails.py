import json

import anyio
import pytest

from evidence_agent.guardrails import build_hooks, check_tool_call


@pytest.mark.parametrize(
    "tool,args",
    [
        ("Read", {"file_path": "app/config.py"}),
        ("Read", {"file_path": ".env.example"}),
        ("Glob", {"pattern": "**/*.tf"}),
        ("Grep", {"pattern": "password", "path": "app"}),
        ("mcp__evidence__record_file_evidence", {"path": "../../anything"}),
        ("StructuredOutput", {"summary": "..."}),
    ],
)
def test_allowed(repo, tool, args):
    assert check_tool_call(repo, tool, args) is None


@pytest.mark.parametrize(
    "tool,args,reason",
    [
        ("Bash", {"command": "ls"}, "not available"),
        ("Write", {"file_path": "x"}, "not available"),
        ("mcp__other__tool", {}, "not available"),
        ("Read", {"file_path": "/etc/passwd"}, "outside"),
        ("Read", {"file_path": "escape"}, "outside"),
        ("Read", {"file_path": ".env"}, "secrets"),
        ("Glob", {"pattern": "/etc/*"}, "relative"),
        ("Glob", {"pattern": "../**/*.py"}, "relative"),
        ("Glob", {"pattern": "*", "path": "/"}, "outside"),
        ("Grep", {"pattern": "KEY", "path": ".env"}, "secrets"),
        ("Grep", {"pattern": "KEY", "glob": ".env"}, "secrets"),
    ],
)
def test_denied(repo, tool, args, reason):
    assert reason in check_tool_call(repo, tool, args)


def test_hook_denies_and_logs(repo, tmp_path):
    log = tmp_path / "activity.jsonl"
    guard = build_hooks(repo, log)["PreToolUse"][0].hooks[0]

    async def call(tool, args):
        return await guard({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": args}, "t1", {"signal": None})

    denied = anyio.run(call, "Read", {"file_path": ".env"})
    allowed = anyio.run(call, "Read", {"file_path": "README.md"})
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert allowed == {}
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    assert [e["decision"] for e in entries] == ["deny", "pass"]
