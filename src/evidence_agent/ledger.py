"""Evidence ledger: the append-only record of what was collected, from where, and when.

The agent never writes evidence text itself. It names a file and a line range
(or a read-only git command), and the ledger reads the bytes from disk, hashes
them and stores them. That way every excerpt in the report can be traced back
to the repository at a specific commit, and the model cannot put words in a
file's mouth.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from .safety import check_git_args, git_command, is_secret_path, redact, resolve_in_repo

MAX_EXCERPT_LINES = 200
MAX_COMMAND_OUTPUT_BYTES = 2_000_000
COMMAND_TIMEOUT_S = 60


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class EvidenceError(ValueError):
    """Raised when a request to record evidence is invalid. The message is shown to the agent."""


@dataclass
class RepoSnapshot:
    path: str
    head_commit: str | None
    branch: str | None
    remote_url: str | None
    dirty: bool | None
    captured_at: str

    @classmethod
    def capture(cls, repo: Path) -> RepoSnapshot:
        def git(*args: str) -> str | None:
            proc = subprocess.run(
                git_command(repo, list(args)), capture_output=True, text=True, timeout=COMMAND_TIMEOUT_S, env=_git_env()
            )
            return proc.stdout.strip() if proc.returncode == 0 else None

        remote = git("remote", "get-url", "origin")
        status = git("status", "--porcelain", "--untracked-files=no")
        return cls(
            path=str(repo.resolve()),
            head_commit=git("rev-parse", "HEAD"),
            branch=git("rev-parse", "--abbrev-ref", "HEAD"),
            remote_url=redact(remote)[0] if remote else None,
            dirty=None if status is None else bool(status),
            captured_at=utc_now(),
        )


@dataclass
class EvidenceItem:
    id: str
    kind: Literal["file", "command"]
    control_ids: list[str]
    summary: str
    collected_at: str
    redacted: bool = False
    # kind == "file"
    path: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    file_sha256: str | None = None
    content_sha256: str | None = None
    excerpt: str | None = None
    # kind == "command"
    command: list[str] | None = None
    exit_code: int | None = None
    output_sha256: str | None = None
    artifact: str | None = None
    truncated: bool = False

    def citation(self) -> str:
        if self.kind == "file":
            return f"{self.path}:{self.start_line}-{self.end_line}"
        return " ".join(self.command or [])


@dataclass
class EvidenceLedger:
    repo: Path
    out_dir: Path
    known_controls: frozenset[str]
    items: list[EvidenceItem] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.repo = self.repo.resolve()
        (self.out_dir / "artifacts").mkdir(parents=True, exist_ok=True)
        self._jsonl = self.out_dir / "ledger.jsonl"
        self._jsonl.touch()
        self._lock = threading.Lock()  # tool calls can run in parallel

    # -- recording -----------------------------------------------------------

    def record_file(self, control_ids: list[str], path: str, start_line: int, end_line: int, summary: str) -> EvidenceItem:
        self._check_controls(control_ids)
        try:
            resolved = resolve_in_repo(self.repo, path)
        except ValueError as e:
            raise EvidenceError(str(e)) from None
        rel = resolved.relative_to(self.repo).as_posix()
        if is_secret_path(rel):
            raise EvidenceError(
                f"{rel} may contain secrets, so its contents are not recorded. "
                "Cite its existence with record_command_evidence (e.g. git ls-files) instead."
            )
        if not resolved.is_file():
            raise EvidenceError(f"{rel} is not a file")
        if start_line < 1 or end_line < start_line:
            raise EvidenceError("line range must satisfy 1 <= start_line <= end_line")
        if end_line - start_line + 1 > MAX_EXCERPT_LINES:
            raise EvidenceError(f"cite at most {MAX_EXCERPT_LINES} lines per item; split it or narrow the range")

        raw = resolved.read_bytes()
        lines = raw.splitlines(keepends=True)
        if start_line > len(lines):
            raise EvidenceError(f"{rel} has only {len(lines)} lines")
        end_line = min(end_line, len(lines))
        cited = b"".join(lines[start_line - 1 : end_line])
        excerpt, redacted = redact(cited.decode("utf-8", errors="replace"))

        item = EvidenceItem(
            id="",
            kind="file",
            control_ids=sorted(set(control_ids)),
            summary=summary.strip(),
            collected_at=utc_now(),
            path=rel,
            start_line=start_line,
            end_line=end_line,
            # Hashes of the original bytes (before redaction), so they can be re-checked against the repo.
            file_sha256=sha256(raw),
            content_sha256=sha256(cited),
            excerpt=excerpt,
            redacted=redacted,
        )
        return self._append(item)

    def record_command(self, control_ids: list[str], git_args: list[str], summary: str) -> EvidenceItem:
        self._check_controls(control_ids)
        exit_code, output, truncated = run_git(self.repo, git_args)
        output, redacted = redact(output)
        item = EvidenceItem(
            id="",
            kind="command",
            control_ids=sorted(set(control_ids)),
            summary=summary.strip(),
            collected_at=utc_now(),
            command=["git", *git_args],
            exit_code=exit_code,
            # Hash of the stored artifact (after redaction), so the package can be checked for tampering.
            output_sha256=sha256(output.encode()),
            redacted=redacted,
            truncated=truncated,
        )
        return self._append(item, artifact_text=output)

    # -- queries -------------------------------------------------------------

    def get(self, evidence_id: str) -> EvidenceItem | None:
        return next((i for i in self.items if i.id == evidence_id), None)

    def coverage(self) -> dict[str, list[str]]:
        cov: dict[str, list[str]] = {c: [] for c in sorted(self.known_controls)}
        for item in self.items:
            for c in item.control_ids:
                cov[c].append(item.id)
        return cov

    # -- internals -----------------------------------------------------------

    def _check_controls(self, control_ids: list[str]) -> None:
        if not control_ids:
            raise EvidenceError("give at least one control id")
        unknown = sorted(set(control_ids) - self.known_controls)
        if unknown:
            raise EvidenceError(f"unknown control ids {unknown}; valid ids: {', '.join(sorted(self.known_controls))}")

    def _append(self, item: EvidenceItem, artifact_text: str | None = None) -> EvidenceItem:
        with self._lock:
            item.id = f"EV-{len(self.items) + 1:04d}"
            if artifact_text is not None:
                artifact = Path("artifacts") / f"{item.id}.txt"
                (self.out_dir / artifact).write_text(artifact_text)
                item.artifact = artifact.as_posix()
            self.items.append(item)
            with self._jsonl.open("a") as f:
                f.write(json.dumps(asdict(item), sort_keys=True) + "\n")
        return item


class GitCommandError(EvidenceError):
    pass


def _git_env() -> dict[str, str]:
    # No global or system config: the user's aliases, pagers and diff drivers stay out of it.
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }


def run_git(repo: Path, args: list[str]) -> tuple[int, str, bool]:
    """Run a vetted read-only git command. Returns (exit code, output, truncated)."""
    problem = check_git_args(args)
    if problem:
        raise GitCommandError(problem)
    try:
        proc = subprocess.run(
            git_command(repo, args),
            capture_output=True,
            timeout=COMMAND_TIMEOUT_S,
            env=_git_env(),
        )
    except subprocess.TimeoutExpired:
        raise GitCommandError(f"git {' '.join(args)} timed out after {COMMAND_TIMEOUT_S}s") from None
    data = proc.stdout + (b"\n[stderr]\n" + proc.stderr if proc.stderr else b"")
    truncated = len(data) > MAX_COMMAND_OUTPUT_BYTES
    return proc.returncode, data[:MAX_COMMAND_OUTPUT_BYTES].decode("utf-8", errors="replace"), truncated
