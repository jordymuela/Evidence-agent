"""PreToolUse hook: keeps the agent read-only, inside the repo, and away from secret files.

The SDK options already limit the toolset; this hook is the second layer, and
it writes every tool call (allowed or denied) to an activity log that ships
with the evidence package, so reviewers can see how the evidence was gathered.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any

from claude_agent_sdk import HookContext, HookMatcher

from .ledger import utc_now
from .safety import OutsideRepoError, is_secret_path, resolve_in_repo
from .tools import tool_names

READ_ONLY_BUILTINS = ("Read", "Glob", "Grep")
# Tools the SDK itself adds to the session: StructuredOutput carries the final
# assessment when `output_format` is set.
HARNESS_TOOLS = ("StructuredOutput",)


def check_tool_call(repo: Path, tool_name: str, tool_input: dict[str, Any]) -> str | None:
    """Return a reason to deny the call, or None to let it through."""
    if tool_name in tool_names() or tool_name in HARNESS_TOOLS:
        return None  # these validate their own inputs
    if tool_name not in READ_ONLY_BUILTINS:
        return f"{tool_name} is not available: this agent only reads the repository"

    try:
        if tool_name == "Read":
            target = resolve_in_repo(repo, tool_input.get("file_path", ""))
            if is_secret_path(target.name):
                return (
                    f"{target.name} may contain secrets and is not read. Its presence is itself evidence: "
                    "record it with record_command_evidence (git ls-files) and assess it under ENG-05."
                )
        elif tool_name == "Glob":
            if tool_input.get("path"):
                resolve_in_repo(repo, tool_input["path"])
            pattern = tool_input.get("pattern", "")
            if pattern.startswith(("/", "~")) or ".." in PurePosixPath(pattern).parts:
                return "glob patterns must be relative to the repository"
        elif tool_name == "Grep":
            if tool_input.get("path"):
                target = resolve_in_repo(repo, tool_input["path"])
                if target.is_file() and is_secret_path(target.name):
                    return f"{target.name} may contain secrets and is not searched"
            if tool_input.get("glob") and is_secret_path(tool_input["glob"]):
                return f"files matching {tool_input['glob']} may contain secrets and are not searched"
    except OutsideRepoError as e:
        return str(e)
    return None


def build_hooks(repo: Path, activity_log: Path) -> dict[str, list[HookMatcher]]:
    repo = repo.resolve()

    async def guard(input_data: dict[str, Any], tool_use_id: str | None, context: HookContext) -> dict[str, Any]:
        tool_name = input_data.get("tool_name", "")
        tool_input = input_data.get("tool_input") or {}
        reason = check_tool_call(repo, tool_name, tool_input)
        with activity_log.open("a") as f:
            entry = {"at": utc_now(), "tool": tool_name, "input": tool_input, "decision": "deny" if reason else "pass"}
            if reason:
                entry["reason"] = reason
            f.write(json.dumps(entry, sort_keys=True) + "\n")
        if reason is None:
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }

    return {"PreToolUse": [HookMatcher(matcher=None, hooks=[guard])]}
