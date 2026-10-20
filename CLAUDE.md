# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`evidence-agent` is a Python CLI built on the Claude Agent SDK (`claude-agent-sdk`). It points an agent at a target git repository, has it collect audit evidence for the engineering controls in `src/evidence_agent/controls/default.yaml` (SOC 2 / ISO 27001 mappings), and writes an evidence package: `report.md`, `assessment.json`, `ledger.jsonl`, `artifacts/`, `agent_activity.jsonl` and `manifest.json`.

## Commands

```bash
uv venv .venv && uv pip install --python .venv/bin/python -e '.[dev]'   # or: pip install -e '.[dev]'
.venv/bin/python -m pytest -q                                            # unit tests (no API calls)
.venv/bin/python -m pytest -q tests/test_safety.py::test_redact_url_credentials   # one test
.venv/bin/python -m pytest -q -k reconcile                               # by keyword
```

A live run calls the model and costs money (roughly $0.35–0.70 for the demo repo or a small repo). Keep live runs small with `--only` and `--max-budget-usd`:

```bash
./examples/make_demo_repo.sh /tmp/demo-payments-api      # throwaway repo with planted control gaps
.venv/bin/evidence-agent /tmp/demo-payments-api --only ENG-01,ENG-05 --max-budget-usd 2 --out /tmp/demo-evidence
```

Auth comes from `ANTHROPIC_API_KEY` or a logged-in Claude Code CLI; the SDK bundles the CLI. `--out` must be outside the target repo and must be empty or not yet exist. The CLI exits 1 when any control ends `not_assessed`. No linter or formatter is configured.

## How a run flows

1. `cli.main` loads the catalog (`controls/__init__.py`), filters it by `--framework` and `--only`, and calls `agent.run`.
2. `agent.run` captures a `RepoSnapshot` (HEAD, branch, dirty flag) and creates the `EvidenceLedger`. It then streams `claude_agent_sdk.query()` using the options from `build_options`, with the prompts from `prompts.py`.
3. The model explores with the built-in `Read`/`Glob`/`Grep` and with `git_inspect`. It records evidence through in-process MCP tools (`tools.py`, server name `evidence`, so tool ids look like `mcp__evidence__record_file_evidence`).
4. The final assessment comes back as structured output (`ASSESSMENT_SCHEMA`, read from `ResultMessage.structured_output`). `reconcile()` then checks it against the ledger:
   - unknown evidence ids are removed;
   - `satisfied`/`partial` with no real evidence becomes `needs_review`;
   - controls the model skipped become `not_assessed`.

   These two statuses are added by code and are not in the schema enum.
5. `report.write_package` renders the files and finally writes `manifest.json`, which holds a SHA-256 for every other file in the package.

## Invariants to preserve

- **The model never supplies evidence text.** `record_file_evidence` takes a path and line range, and `record_command_evidence` takes git args. The ledger reads and hashes the bytes itself. Don't add tool parameters that accept excerpt or output text from the model.
- **Hashes differ by evidence kind.** File evidence hashes the *original* bytes before `redact()` runs, so they can be checked against the repo. Command evidence's `output_sha256` hashes the *stored, redacted* artifact. The report's "How to verify" section documents this.
- **Tool access is restricted in two layers, and both must change together.**
  - Layer 1, in `build_options`: `tools`, `allowed_tools`, `disallowed_tools` and `permission_mode="dontAsk"`.
  - Layer 2, in `guardrails.py`: a `PreToolUse` hook that denies by default. It allows `tool_names()`, `READ_ONLY_BUILTINS` and `HARNESS_TOOLS`. It also confines paths to the repo (symlinks are resolved) and blocks secret files.
  - A new tool must be added to `tool_names()` (custom) or `READ_ONLY_BUILTINS` (built-in).
  - Any tool the SDK injects itself goes in `HARNESS_TOOLS`. Denying `StructuredOutput` silently drops the final assessment.
- **The target repo is untrusted input.** `setting_sources=[]` and `strict_mcp_config=True` keep its `CLAUDE.md`, `.claude/settings.json` hooks and `.mcp.json` from loading. The system prompt tells the model to treat repo content as data and to record injection attempts as evidence.
- **All git access goes through `ledger.run_git`.**
  - It calls `safety.check_git_args`, which allows only read-only subcommands and blocks flags such as `--output` and `--ext-diff`.
  - It builds the command with `safety.git_command`, which disables fsmonitor and hooks and sets `safe.directory`.
  - It runs with `_git_env()`, so no user or system git config is loaded.
  - Internal calls in `RepoSnapshot.capture` use the same command builder and environment.
- **Secret handling lives in `safety.py`.** It holds the secret-file globs (`is_secret_path`) and the redaction patterns (`redact`). Redaction deliberately leaves values that are code references unmasked, such as `os.environ[...]`, `settings.x` and calls. The tests in `test_safety.py` pin both directions, so update them when you change a pattern.
- **Tool handlers are async but push blocking work to `anyio.to_thread`.** The model can call tools in parallel, so `EvidenceLedger._append` assigns ids (`EV-0001`, …) and writes `ledger.jsonl` under a lock.

## Changing the schema or the catalog

- **New assessment fields:** update `ASSESSMENT_SCHEMA`, the placeholder entry in `reconcile()`, and `report.render_markdown`. The schema uses `additionalProperties: false`, so every field must also be listed in `required`.
- **New controls:** add them to `default.yaml` (`id`, `title`, `objective`, `frameworks`, `look_for`); ids must be unique. The ledger rejects control ids outside the loaded catalog. `--controls` accepts a custom catalog with the same shape.

## Tests

- `tests/conftest.py` builds a throwaway git repo for each test. It contains a committed `.env`, a hardcoded password, an open security group and a symlink that escapes the repo.
- Tests call tool handlers directly (`build_tools(...)[i].handler(args)`) and call the hook callback directly. No test reaches the model.
- Keep fake secrets obviously fake, e.g. `AKIAIOSFODNN7EXAMPLE` or `sk_test_not_a_real_key`. GitHub push protection rejects pushes containing realistic Stripe or AWS keys.
