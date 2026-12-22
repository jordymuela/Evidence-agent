# evidence-agent

An engineering agent that collects audit evidence from a code repository for SOC 2 and ISO 27001
style controls. It assesses each control against what the repository shows and writes an evidence
package that an auditor can verify. It is built on the [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk)
(Python).

```
evidence-agent ~/src/payments-api --framework soc2
```

The output is a directory containing:

| File | What it is |
|---|---|
| `report.md` | Per-control status (satisfied / partial / gap / external / not applicable), rationale, gaps, evidence to request outside the repo, and recommendations. Every claim cites an evidence id. |
| `assessment.json` | The same, machine-readable, plus the full evidence list and run metadata (model, cost, session id). |
| `ledger.jsonl` | Append-only evidence log: file + line range or git command, SHA-256 hashes, timestamp. |
| `artifacts/` | Full output of each recorded git command. |
| `agent_activity.jsonl` | Every tool call the agent made, including denied ones. |
| `manifest.json` | SHA-256 of every file in the package, so later edits are detectable. |

See [`examples/demo-report.md`](examples/demo-report.md) for a real run against a deliberately flawed
demo service. That run assessed 8 controls and cost $0.35.

## Why the evidence can be trusted

The model never writes evidence text. It calls `record_file_evidence(path, start_line, end_line)` or
`record_command_evidence(git_args)`. The tool then reads the bytes from disk itself, hashes them and
stores them. So every excerpt in the report is what was in the file at the recorded commit. After the
run, `reconcile()` checks the assessment against the ledger:

- a cited evidence id that doesn't exist is removed
- a control marked satisfied or partial with no real evidence becomes `needs_review`
- a control the agent skipped becomes `not_assessed`, and the CLI exits 1

All of these show up under "Integrity checks" in the report.

## Safety model

The repository under review is treated as untrusted input.

- **Read-only.** The only built-in tools are `Read`, `Glob` and `Grep`. Git access goes through a
  custom tool that permits read-only subcommands (`log`, `show`, `ls-files`, `blame`, …). It blocks
  flags that write files or run programs (`--output`, `--ext-diff`, …) and runs git with no user or
  system config, `core.fsmonitor` off and hooks disabled. `permission_mode="dontAsk"` denies anything
  that isn't pre-approved.
- **Stays in the repo.** A `PreToolUse` hook denies any path that resolves outside the repository,
  including through symlinks.
- **Doesn't touch secrets.** `.env`, keys, Terraform state and similar files are never read. Whether
  they are tracked in git is recorded as evidence. Recorded excerpts are scanned and secret-looking
  values are masked. The hashes are taken from the original bytes, so they still verify against the repo.
- **Ignores the repo's agent config.** `setting_sources=[]` and `strict_mcp_config=True` mean the
  target repo's `CLAUDE.md`, `.claude/settings.json` hooks and `.mcp.json` servers are never loaded.
  A hostile repo can't use them to run code or steer the agent.
- **Prompt-injection aware.** The system prompt tells the agent to treat repository content as data
  and to record attempts to steer it as integrity concerns. The demo repo includes one.

## Install and run

Requires Python 3.10+ and an Anthropic credential: `ANTHROPIC_API_KEY`, or a logged-in Claude Code
CLI. The SDK bundles the CLI.

```
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'

evidence-agent /path/to/repo                       # all 18 controls
evidence-agent /path/to/repo --framework iso27001  # only controls mapped to ISO 27001
evidence-agent /path/to/repo --only ENG-01,ENG-05  # specific controls
evidence-agent /path/to/repo --controls my-controls.yaml --out ./evidence/q3
```

Options: `--model` (default `claude-opus-5-5`), `--effort` (default `high`), `--max-budget-usd`
(default 25; the run stops when spend reaches it), `--max-turns` (default 300).

To try it on the demo repo:

```
./examples/make_demo_repo.sh /tmp/demo-payments-api
evidence-agent /tmp/demo-payments-api --out /tmp/demo-evidence
```

## Controls

[`src/evidence_agent/controls/default.yaml`](src/evidence_agent/controls/default.yaml) defines 18
engineering controls:

- peer review
- CI testing
- dependency scanning
- SAST
- secrets
- encryption in transit and at rest
- authentication
- least privilege
- logging
- monitoring
- infrastructure as code
- environment separation
- backups
- incident response
- network boundaries
- container hardening
- secure development policy

Each control is mapped to SOC 2 TSC criteria and ISO 27001:2022 Annex A controls. The mappings are
starting points: align them with your own control matrix and auditor. To use your own catalog, pass
`--controls` with a file in the same shape.

## Layout

```
src/evidence_agent/
  cli.py          argument parsing, output directory, exit code
  agent.py        ClaudeAgentOptions, the query() loop, assessment schema, reconcile()
  prompts.py      system prompt and per-run task prompt
  tools.py        in-process MCP tools: record_file_evidence, record_command_evidence, git_inspect, coverage_status
  guardrails.py   PreToolUse hook (read-only, in-repo, no secrets) and the activity log
  ledger.py       evidence ledger, hashing, repo snapshot, safe git runner
  safety.py       secret-file patterns, redaction, path confinement, git allowlist
  report.py       report.md, assessment.json, manifest.json
  controls/       catalog loader and default.yaml
tests/            unit tests against a throwaway git repo (no API calls)
```

`pytest` runs the 69 unit tests. They cover the guardrails, the ledger, redaction, the tools,
reconciliation and report generation, and they make no API calls.

## Next steps

- **Platform evidence.** Many controls are decided outside the repo. Examples are branch protection,
  required checks, IAM as deployed and cloud logging retention. Add read-only tools for the GitHub
  API and your cloud provider so those controls move from `external` to assessed.
- **Large repos and monorepos.** Use `AgentDefinition` subagents, one per control family, to keep
  each context small.
- **Scheduled runs.** Run quarterly or on release tags in CI and diff `assessment.json` between
  runs. That gives an auditor evidence that the controls operated over the period.

## Licence

MIT. See [LICENSE](LICENSE).
