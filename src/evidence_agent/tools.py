"""In-process MCP tools the agent uses to record evidence.

Built-in Read/Glob/Grep are for looking around. These tools are the only way
anything reaches the evidence package, and each one re-reads the source
itself rather than trusting text supplied by the model.
"""

from __future__ import annotations

import json
from functools import partial
from typing import Any

import anyio
from claude_agent_sdk import SdkMcpTool, ToolAnnotations, create_sdk_mcp_server, tool

from .controls import Control
from .ledger import EvidenceError, EvidenceLedger, run_git

SERVER_NAME = "evidence"
INSPECT_OUTPUT_CHARS = 30_000


def tool_names() -> list[str]:
    return [f"mcp__{SERVER_NAME}__{n}" for n in ("record_file_evidence", "record_command_evidence", "git_inspect", "coverage_status")]


def _text(payload: Any, is_error: bool = False) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2)
    result: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    if is_error:
        result["is_error"] = True
    return result


_CONTROL_IDS = {"type": "array", "items": {"type": "string"}, "minItems": 1, "description": "Control ids this evidence supports, e.g. [\"ENG-01\"]"}
_GIT_ARGS = {
    "type": "array",
    "items": {"type": "string"},
    "minItems": 1,
    "description": "Arguments after `git`, one per element, e.g. [\"log\", \"--merges\", \"-n\", \"50\", \"--format=%H %an %s\"]",
}


def build_server(ledger: EvidenceLedger, controls: list[Control]):
    return create_sdk_mcp_server(name=SERVER_NAME, version="0.1.0", tools=build_tools(ledger, controls))


def build_tools(ledger: EvidenceLedger, controls: list[Control]) -> list[SdkMcpTool[Any]]:
    titles = {c.id: c.title for c in controls}

    @tool(
        "record_file_evidence",
        "Record lines of a repository file as evidence for one or more controls. The tool reads and hashes the "
        "lines itself; cite the narrowest range that shows the control (max 200 lines). Returns the evidence id.",
        {
            "type": "object",
            "properties": {
                "control_ids": _CONTROL_IDS,
                "path": {"type": "string", "description": "Path relative to the repository root"},
                "start_line": {"type": "integer", "minimum": 1},
                "end_line": {"type": "integer", "minimum": 1},
                "summary": {"type": "string", "description": "One or two sentences: what these lines show and why it matters for the control"},
            },
            "required": ["control_ids", "path", "start_line", "end_line", "summary"],
            "additionalProperties": False,
        },
    )
    async def record_file_evidence(args: dict[str, Any]) -> dict[str, Any]:
        try:
            item = await anyio.to_thread.run_sync(
                partial(ledger.record_file, args["control_ids"], args["path"], args["start_line"], args["end_line"], args["summary"])
            )
        except EvidenceError as e:
            return _text(str(e), is_error=True)
        return _text({"evidence_id": item.id, "citation": item.citation(), "redacted": item.redacted})

    @tool(
        "record_command_evidence",
        "Run a read-only git command and record its full output as evidence (e.g. merge history showing reviews, "
        "the list of tracked files proving a secret file is or is not committed). Returns the evidence id and the "
        "first part of the output.",
        {
            "type": "object",
            "properties": {
                "control_ids": _CONTROL_IDS,
                "git_args": _GIT_ARGS,
                "summary": {"type": "string", "description": "What the output demonstrates for the control"},
            },
            "required": ["control_ids", "git_args", "summary"],
            "additionalProperties": False,
        },
    )
    async def record_command_evidence(args: dict[str, Any]) -> dict[str, Any]:
        try:
            item = await anyio.to_thread.run_sync(partial(ledger.record_command, args["control_ids"], args["git_args"], args["summary"]))
        except EvidenceError as e:
            return _text(str(e), is_error=True)
        preview = (ledger.out_dir / item.artifact).read_text()[:4000] if item.artifact else ""
        return _text({"evidence_id": item.id, "exit_code": item.exit_code, "output_preview": preview})

    @tool(
        "git_inspect",
        "Run a read-only git command to investigate history without recording it (log, show, ls-files, ls-tree, "
        "rev-parse, rev-list, shortlog, blame, describe, status, diff, cat-file, for-each-ref, count-objects).",
        {
            "type": "object",
            "properties": {"git_args": _GIT_ARGS},
            "required": ["git_args"],
            "additionalProperties": False,
        },
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    async def git_inspect(args: dict[str, Any]) -> dict[str, Any]:
        try:
            exit_code, output, _ = await anyio.to_thread.run_sync(run_git, ledger.repo, args["git_args"])
        except EvidenceError as e:
            return _text(str(e), is_error=True)
        if len(output) > INSPECT_OUTPUT_CHARS:
            output = output[:INSPECT_OUTPUT_CHARS] + f"\n[... truncated; {len(output)} chars total. Narrow the query.]"
        return _text(f"exit code {exit_code}\n{output}", is_error=exit_code != 0)

    @tool(
        "coverage_status",
        "Show how many evidence items have been recorded for each control so far.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    async def coverage_status(args: dict[str, Any]) -> dict[str, Any]:
        return _text({cid: {"title": titles[cid], "evidence_ids": ids} for cid, ids in ledger.coverage().items()})

    return [record_file_evidence, record_command_evidence, git_inspect, coverage_status]
