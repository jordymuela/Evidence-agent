import json

import anyio

from evidence_agent.agent import RunConfig, RunResult, build_options, reconcile
from evidence_agent.ledger import RepoSnapshot
from evidence_agent.report import write_package
from evidence_agent.tools import build_tools, tool_names


def _entry(cid, status, evidence=()):
    return {
        "control_id": cid,
        "status": status,
        "rationale": f"{cid} rationale",
        "evidence_ids": list(evidence),
        "gaps": [],
        "external_evidence_needed": [],
        "recommendations": [],
    }


def test_options_are_read_only_and_isolated(repo, tmp_path, controls, ledger):
    opts = build_options(RunConfig(repo=repo, out_dir=tmp_path / "out", controls=controls), ledger)
    assert opts.tools == ["Read", "Glob", "Grep"]
    assert set(opts.allowed_tools) == {"Read", "Glob", "Grep", *tool_names()}
    assert opts.permission_mode == "dontAsk"
    assert opts.setting_sources == [] and opts.strict_mcp_config
    assert {"Bash", "Write", "Edit"} <= set(opts.disallowed_tools)
    assert opts.output_format["type"] == "json_schema"
    assert opts.model == "claude-opus-5-5"


def test_tools_return_ids_and_errors(ledger, controls):
    tools = {t.name: t for t in build_tools(ledger, controls)}

    async def go():
        ok = await tools["record_file_evidence"].handler(
            {"control_ids": ["ENG-01"], "path": ".github/CODEOWNERS", "start_line": 1, "end_line": 2, "summary": "owners"}
        )
        bad = await tools["record_file_evidence"].handler(
            {"control_ids": ["ENG-05"], "path": ".env", "start_line": 1, "end_line": 1, "summary": "x"}
        )
        git = await tools["git_inspect"].handler({"git_args": ["push"]})
        cov = await tools["coverage_status"].handler({})
        return ok, bad, git, cov

    ok, bad, git, cov = anyio.run(go)
    assert json.loads(ok["content"][0]["text"])["evidence_id"] == "EV-0001"
    assert bad["is_error"] and "secrets" in bad["content"][0]["text"]
    assert git["is_error"] and "not allowed" in git["content"][0]["text"]
    assert json.loads(cov["content"][0]["text"])["ENG-01"]["evidence_ids"] == ["EV-0001"]


def test_reconcile_holds_assessment_to_ledger(ledger, controls):
    ledger.record_file(["ENG-01"], ".github/CODEOWNERS", 1, 2, "owners")
    raw = {
        "repository_overview": "demo",
        "summary": "demo",
        "controls": [
            _entry("ENG-01", "satisfied", ["EV-0001", "EV-0042"]),
            _entry("ENG-02", "satisfied", ["EV-0099"]),
            _entry("ENG-03", "gap"),
            _entry("ENG-77", "satisfied"),
        ],
    }
    out, warnings = reconcile(raw, controls, ledger)
    by_id = {e["control_id"]: e for e in out["controls"]}
    assert [e["control_id"] for e in out["controls"]] == [c.id for c in controls]
    assert by_id["ENG-01"]["status"] == "satisfied" and by_id["ENG-01"]["evidence_ids"] == ["EV-0001"]
    assert by_id["ENG-02"]["status"] == "needs_review" and by_id["ENG-02"]["agent_status"] == "satisfied"
    assert by_id["ENG-03"]["status"] == "gap"
    assert by_id["ENG-04"]["status"] == "not_assessed"
    assert any("ENG-77" in w for w in warnings) and any("EV-0042" in w for w in warnings)


def test_package_and_manifest(repo, ledger, controls):
    ledger.record_file(["ENG-01"], ".github/CODEOWNERS", 1, 2, "owners")
    ledger.record_command(["ENG-05"], ["ls-files", ".env"], ".env tracked")
    assessment, warnings = reconcile(
        {"repository_overview": "o", "summary": "s", "controls": [_entry("ENG-01", "satisfied", ["EV-0001"])]}, controls, ledger
    )
    result = RunResult(RepoSnapshot.capture(repo), ledger, assessment, warnings, {"model": "m", "effort": "high"})
    report = write_package(result, controls, ledger.out_dir).read_text()
    assert "EV-0001" in report and "@acme/platform" in report
    assert "Evidence not cited" in report and "EV-0002" in report
    manifest = json.loads((ledger.out_dir / "manifest.json").read_text())
    assert {"assessment.json", "report.md", "ledger.jsonl", "artifacts/EV-0002.txt"} <= set(manifest)
