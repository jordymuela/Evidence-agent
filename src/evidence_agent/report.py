"""Writes the evidence package: assessment.json, report.md and a hash manifest."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from .agent import RunResult
from .controls import Control
from .ledger import sha256, utc_now

STATUS_LABEL = {
    "satisfied": "Satisfied",
    "partial": "Partial",
    "gap": "Gap",
    "external": "Needs external evidence",
    "not_applicable": "Not applicable",
    "needs_review": "Needs review",
    "not_assessed": "Not assessed",
}


def write_package(result: RunResult, controls: list[Control], out_dir: Path, framework: str | None = None) -> Path:
    generated_at = utc_now()
    package = {
        "generated_at": generated_at,
        "framework": framework,
        "repository": asdict(result.snapshot),
        "run": result.run_info,
        "warnings": result.warnings,
        "assessment": result.assessment,
        "evidence": [asdict(i) for i in result.ledger.items],
    }
    (out_dir / "assessment.json").write_text(json.dumps(package, indent=2) + "\n")
    report = out_dir / "report.md"
    report.write_text(render_markdown(result, controls, framework, generated_at))
    write_manifest(out_dir)
    return report


def write_manifest(out_dir: Path) -> None:
    """SHA-256 of every file in the package, so later edits are detectable."""
    files = sorted(p for p in out_dir.rglob("*") if p.is_file() and p.name != "manifest.json")
    manifest = {p.relative_to(out_dir).as_posix(): sha256(p.read_bytes()) for p in files}
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


def render_markdown(result: RunResult, controls: list[Control], framework: str | None, generated_at: str) -> str:
    snap = result.snapshot
    assessment = result.assessment or {}
    entries = {e["control_id"]: e for e in assessment.get("controls", [])}
    by_control = {c.id: c for c in controls}

    out: list[str] = [f"# Engineering control evidence: {Path(snap.path).name}", ""]
    out += [
        "| | |",
        "|---|---|",
        f"| Repository | `{snap.path}` |",
        f"| Remote | {snap.remote_url or 'n/a'} |",
        f"| Commit | `{snap.head_commit or 'n/a'}` ({snap.branch or 'n/a'}) |",
        f"| Uncommitted changes | {'yes' if snap.dirty else 'no' if snap.dirty is False else 'unknown'} |",
        f"| Framework | {framework or 'all mapped frameworks'} |",
        f"| Generated | {generated_at} |",
        f"| Model | {result.run_info.get('model')} (effort {result.run_info.get('effort')}) |",
        "",
    ]
    if snap.dirty:
        out += ["> **Note:** the working tree had uncommitted changes, so some evidence may not match the commit above.", ""]
    if result.warnings:
        out += ["## Integrity checks", "", *[f"- {w}" for w in result.warnings], ""]

    if assessment.get("summary"):
        out += ["## Summary", "", assessment["summary"], ""]
    if assessment.get("repository_overview"):
        out += ["## Repository overview", "", assessment["repository_overview"], ""]

    out += ["## Controls", "", "| Control | Title | Mapping | Status | Evidence |", "|---|---|---|---|---|"]
    for c in controls:
        e = entries.get(c.id, {})
        out.append(
            f"| [{c.id}](#{c.id.lower()}) | {c.title} | {c.refs(framework)} | "
            f"{STATUS_LABEL.get(e.get('status', 'not_assessed'), e.get('status'))} | {len(e.get('evidence_ids', []))} |"
        )
    out.append("")

    for c in controls:
        e = entries.get(c.id, {})
        status = e.get("status", "not_assessed")
        out += [f"### {c.id}", "", f"**{c.title}** · {c.refs(framework)} · **{STATUS_LABEL.get(status, status)}**", ""]
        if e.get("agent_status"):
            out += [f"_The agent marked this {e['agent_status']} but cited no recorded evidence._", ""]
        out += [f"_Objective:_ {c.objective}", ""]
        if e.get("rationale"):
            out += [e["rationale"], ""]
        for title, key in (("Gaps", "gaps"), ("Evidence to request outside the repository", "external_evidence_needed"), ("Recommendations", "recommendations")):
            if e.get(key):
                out += [f"**{title}**", "", *[f"- {x}" for x in e[key]], ""]
        if e.get("evidence_ids"):
            out += ["**Evidence**", ""]
            for eid in e["evidence_ids"]:
                out += _render_evidence(result, eid)
        out.append("")

    # Evidence that no assessment cited still belongs in the package.
    cited = {eid for e in entries.values() for eid in e.get("evidence_ids", [])}
    uncited = [i for i in result.ledger.items if i.id not in cited]
    if uncited:
        out += ["## Evidence not cited in an assessment", ""]
        for item in uncited:
            out += _render_evidence(result, item.id, controls=by_control)

    out += [
        "## How to verify this package",
        "",
        "- `ledger.jsonl` lists every evidence item in the order it was collected; `artifacts/` holds full command output.",
        "- For file evidence, `content_sha256` is the SHA-256 of the cited lines as they were on disk (before any redaction), "
        "and `file_sha256` is the whole file. Check them out at the commit above and compare.",
        "- For command evidence, `output_sha256` is the SHA-256 of the stored artifact. Re-run the command at the commit above to compare.",
        "- `agent_activity.jsonl` records every tool call the agent made, including denied ones.",
        "- `manifest.json` holds the SHA-256 of every other file in this package.",
        "",
    ]
    return "\n".join(out)


def _render_evidence(result: RunResult, eid: str, controls: dict[str, Control] | None = None) -> list[str]:
    item = result.ledger.get(eid)
    if item is None:
        return []
    tag = f" ({', '.join(item.control_ids)})" if controls else ""
    lines = [f"- **{item.id}**{tag} `{item.citation()}`: {item.summary}"]
    meta = [f"collected {item.collected_at}"]
    if item.kind == "file":
        meta.append(f"lines sha256 `{item.content_sha256[:16]}…`")
    else:
        meta.append(f"exit {item.exit_code}, output sha256 `{(item.output_sha256 or '')[:16]}…`, full output in `{item.artifact}`")
    if item.redacted:
        meta.append("secrets redacted")
    if item.truncated:
        meta.append("output truncated")
    lines.append(f"  <sub>{'; '.join(meta)}</sub>")
    body = item.excerpt if item.kind == "file" else _artifact_head(result, item.artifact)
    if body:
        fence = "````" if "```" in body else "```"
        lines += ["", f"  {fence}", *[f"  {line}" for line in body.rstrip("\n").splitlines()], f"  {fence}", ""]
    return lines


def _artifact_head(result: RunResult, artifact: str | None, max_lines: int = 40) -> str:
    if not artifact:
        return ""
    text = (result.ledger.out_dir / artifact).read_text().splitlines()
    head = "\n".join(text[:max_lines])
    return head + (f"\n… ({len(text) - max_lines} more lines in {artifact})" if len(text) > max_lines else "")
