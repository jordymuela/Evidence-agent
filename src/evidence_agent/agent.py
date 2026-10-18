"""Runs the evidence-collection agent and checks its assessment against the ledger."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
    query,
)

from .controls import Control
from .guardrails import READ_ONLY_BUILTINS, build_hooks
from .ledger import EvidenceLedger, RepoSnapshot
from .prompts import SYSTEM_PROMPT, task_prompt
from .tools import SERVER_NAME, build_server, tool_names

DEFAULT_MODEL = "claude-opus-5-5"
STATUSES = ["satisfied", "partial", "gap", "not_applicable", "external"]

ASSESSMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "repository_overview": {
            "type": "string",
            "description": "What the system is, its stack, and where its CI, infrastructure and deployment config live.",
        },
        "summary": {"type": "string", "description": "Overall posture and the most important gaps, for an auditor."},
        "controls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "control_id": {"type": "string"},
                    "status": {"type": "string", "enum": STATUSES},
                    "rationale": {"type": "string"},
                    "evidence_ids": {"type": "array", "items": {"type": "string"}},
                    "gaps": {"type": "array", "items": {"type": "string"}},
                    "external_evidence_needed": {"type": "array", "items": {"type": "string"}},
                    "recommendations": {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "control_id",
                    "status",
                    "rationale",
                    "evidence_ids",
                    "gaps",
                    "external_evidence_needed",
                    "recommendations",
                ],
                "additionalProperties": False,
            },
        },
    },
    "required": ["repository_overview", "summary", "controls"],
    "additionalProperties": False,
}


@dataclass
class RunConfig:
    repo: Path
    out_dir: Path
    controls: list[Control]
    framework: str | None = None
    model: str = DEFAULT_MODEL
    effort: str = "high"
    max_turns: int = 300
    max_budget_usd: float | None = 25.0


@dataclass
class RunResult:
    snapshot: RepoSnapshot
    ledger: EvidenceLedger
    assessment: dict[str, Any] | None
    warnings: list[str] = field(default_factory=list)
    run_info: dict[str, Any] = field(default_factory=dict)


def build_options(cfg: RunConfig, ledger: EvidenceLedger) -> ClaudeAgentOptions:
    return ClaudeAgentOptions(
        model=cfg.model,
        effort=cfg.effort,
        system_prompt=SYSTEM_PROMPT,
        cwd=str(cfg.repo),
        # Only read-only built-ins exist in this session, plus the evidence tools.
        tools=list(READ_ONLY_BUILTINS),
        allowed_tools=[*READ_ONLY_BUILTINS, *tool_names()],
        disallowed_tools=["Bash", "Write", "Edit", "NotebookEdit", "WebFetch", "WebSearch", "Agent"],
        # Anything not pre-approved above is denied rather than prompted for.
        permission_mode="dontAsk",
        mcp_servers={SERVER_NAME: build_server(ledger, cfg.controls)},
        hooks=build_hooks(cfg.repo, cfg.out_dir / "agent_activity.jsonl"),
        # The repo is untrusted: don't load its CLAUDE.md, .claude/settings.json hooks,
        # or .mcp.json servers, or the operator's user settings.
        setting_sources=[],
        strict_mcp_config=True,
        output_format={"type": "json_schema", "schema": ASSESSMENT_SCHEMA},
        max_turns=cfg.max_turns,
        max_budget_usd=cfg.max_budget_usd,
    )


async def run(cfg: RunConfig, log: Callable[[str], None] = lambda s: print(s, file=sys.stderr)) -> RunResult:
    cfg.out_dir.mkdir(parents=True, exist_ok=True)
    snapshot = RepoSnapshot.capture(cfg.repo)
    ledger = EvidenceLedger(cfg.repo, cfg.out_dir, frozenset(c.id for c in cfg.controls))
    options = build_options(cfg, ledger)

    log(f"Collecting evidence for {len(cfg.controls)} controls in {snapshot.path} @ {snapshot.head_commit or 'no git HEAD'}")
    result: ResultMessage | None = None
    async for message in query(prompt=task_prompt(cfg.controls, snapshot, cfg.framework), options=options):
        if isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, ToolUseBlock):
                    log(f"  -> {_describe_call(block)}")
                elif isinstance(block, TextBlock) and block.text.strip():
                    log(f"  {block.text.strip()[:300]}")
        elif isinstance(message, ResultMessage):
            result = message

    run_info: dict[str, Any] = {"model": cfg.model, "effort": cfg.effort}
    warnings: list[str] = []
    assessment = None
    if result is None:
        warnings.append("The agent ended without a result message.")
    else:
        run_info |= {
            "session_id": result.session_id,
            "num_turns": result.num_turns,
            "duration_ms": result.duration_ms,
            "total_cost_usd": result.total_cost_usd,
            "outcome": result.subtype,
        }
        if result.is_error or result.structured_output is None:
            warnings.append(
                f"The agent did not return a final assessment (outcome: {result.subtype}"
                f"{'; ' + '; '.join(result.errors) if result.errors else ''}). "
                "Evidence collected so far is kept; every control is marked not_assessed."
            )
        else:
            assessment = result.structured_output

    assessment, check_warnings = reconcile(assessment, cfg.controls, ledger)
    warnings += check_warnings
    return RunResult(snapshot=snapshot, ledger=ledger, assessment=assessment, warnings=warnings, run_info=run_info)


def reconcile(assessment: dict[str, Any] | None, controls: list[Control], ledger: EvidenceLedger) -> tuple[dict[str, Any], list[str]]:
    """Hold the model's assessment to the ledger.

    - every catalog control gets exactly one entry (missing ones become not_assessed)
    - evidence ids that don't exist in the ledger are removed
    - satisfied/partial without any real evidence become needs_review
    """
    warnings: list[str] = []
    assessment = dict(assessment or {"repository_overview": "", "summary": "", "controls": []})
    by_id: dict[str, dict[str, Any]] = {}
    for entry in assessment.get("controls", []):
        cid = entry.get("control_id")
        if cid not in {c.id for c in controls}:
            warnings.append(f"Dropped assessment for unknown control {cid!r}.")
        elif cid in by_id:
            warnings.append(f"{cid} was assessed more than once; kept the first.")
        else:
            by_id[cid] = dict(entry)

    reconciled = []
    for c in controls:
        entry = by_id.get(c.id)
        if entry is None:
            if assessment.get("controls"):
                warnings.append(f"{c.id} was not assessed by the agent.")
            entry = {
                "control_id": c.id,
                "status": "not_assessed",
                "rationale": "",
                "evidence_ids": [],
                "gaps": [],
                "external_evidence_needed": [],
                "recommendations": [],
            }
        cited = list(dict.fromkeys(entry.get("evidence_ids", [])))
        valid = [e for e in cited if ledger.get(e) is not None]
        if missing := sorted(set(cited) - set(valid)):
            warnings.append(f"{c.id} cited evidence ids that do not exist: {', '.join(missing)}; removed.")
        entry["evidence_ids"] = valid
        if entry["status"] in ("satisfied", "partial") and not valid:
            warnings.append(f"{c.id} was marked {entry['status']} without recorded evidence; changed to needs_review.")
            entry["agent_status"] = entry["status"]
            entry["status"] = "needs_review"
        reconciled.append(entry)

    assessment["controls"] = reconciled
    return assessment, warnings


def _describe_call(block: ToolUseBlock) -> str:
    name = block.name.removeprefix(f"mcp__{SERVER_NAME}__")
    args = block.input
    if name == "Read":
        return f"Read {args.get('file_path')}"
    if name == "Glob":
        return f"Glob {args.get('pattern')}"
    if name == "Grep":
        return f"Grep {args.get('pattern')!r} {args.get('path') or args.get('glob') or ''}".rstrip()
    if name == "record_file_evidence":
        return f"record {','.join(args.get('control_ids', []))} {args.get('path')}:{args.get('start_line')}-{args.get('end_line')}"
    if name in ("record_command_evidence", "git_inspect"):
        prefix = f"record {','.join(args.get('control_ids', []))} " if name == "record_command_evidence" else ""
        return f"{prefix}git {' '.join(args.get('git_args', []))}"[:200]
    return name
