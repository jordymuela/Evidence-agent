"""Command line entry point: `evidence-agent <repo>`."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import anyio

from .agent import DEFAULT_MODEL, RunConfig, run
from .controls import load_catalog
from .report import write_package


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="evidence-agent",
        description="Collect SOC 2 / ISO 27001 engineering evidence from a repository. Never modifies the repository.",
    )
    p.add_argument("repo", type=Path, help="path to the repository to review")
    p.add_argument("--framework", choices=["soc2", "iso27001"], help="only assess controls mapped to this framework")
    p.add_argument("--controls", type=Path, help="custom control catalog (YAML, same shape as controls/default.yaml)")
    p.add_argument("--only", help="comma-separated control ids to assess, e.g. ENG-01,ENG-05")
    p.add_argument("--out", type=Path, help="output directory (default: ./evidence/<repo>-<timestamp>)")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--max-turns", type=int, default=300)
    p.add_argument("--max-budget-usd", type=float, default=25.0, help="stop the run when spend reaches this (default 25)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    repo = args.repo.resolve()
    if not repo.is_dir():
        print(f"error: {repo} is not a directory", file=sys.stderr)
        return 2

    controls = load_catalog(args.controls, args.framework)
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        unknown = wanted - {c.id for c in controls}
        if unknown:
            print(f"error: unknown control ids {sorted(unknown)}", file=sys.stderr)
            return 2
        controls = [c for c in controls if c.id in wanted]

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = (args.out or Path("evidence") / f"{repo.name}-{stamp}").resolve()
    if out_dir == repo or repo in out_dir.parents:
        print("error: write the evidence package outside the repository under review", file=sys.stderr)
        return 2
    if out_dir.exists() and any(out_dir.iterdir()):
        print(f"error: {out_dir} already exists and is not empty", file=sys.stderr)
        return 2

    cfg = RunConfig(
        repo=repo,
        out_dir=out_dir,
        controls=controls,
        framework=args.framework,
        model=args.model,
        effort=args.effort,
        max_turns=args.max_turns,
        max_budget_usd=args.max_budget_usd,
    )
    result = anyio.run(run, cfg)
    report = write_package(result, controls, out_dir, args.framework)

    counts: dict[str, int] = {}
    for entry in (result.assessment or {}).get("controls", []):
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1
    print(f"\nEvidence items: {len(result.ledger.items)}", file=sys.stderr)
    print("Statuses: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())), file=sys.stderr)
    if cost := result.run_info.get("total_cost_usd"):
        print(f"Cost: ${cost:.2f}", file=sys.stderr)
    for w in result.warnings:
        print(f"warning: {w}", file=sys.stderr)
    print(report)
    return 1 if result.assessment is None or any(e["status"] == "not_assessed" for e in result.assessment["controls"]) else 0


if __name__ == "__main__":
    sys.exit(main())
