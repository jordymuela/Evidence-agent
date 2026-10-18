"""Read-only and secret-handling rules shared by the hooks and the evidence tools.

The repository under review is untrusted input. Everything here exists so the
agent can look at it without changing it, leaving it, or copying secrets into
the evidence package.
"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path, PurePosixPath

# Files whose contents may be secrets. The agent may note that they exist
# (that is evidence for ENG-05), but never read them.
SECRET_FILE_GLOBS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    "*.tfstate",
    "*.tfstate.*",
    "*.tfvars",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".git-credentials",
    "credentials",
    "credentials.json",
    "service-account*.json",
    "*.kdbx",
)
SECRET_FILE_ALLOW = (".env.example", ".env.sample", ".env.template", ".env.dist")

# Values that sit in a secret-looking assignment but are clearly not secrets,
# e.g. `password = os.environ["DB_PASSWORD"]`. These are good evidence and
# should stay readable.
_NOT_A_SECRET = re.compile(
    r"(?i)^(os\.environ|os\.getenv|process\.env|env\(|\$\{|\$\(|var\.|local\.|data\.|module\.|"
    r"aws_secretsmanager|secretsmanager|vault|ssm|getenv|System\.getenv|ENV\[|<|\{\{|none|null|true|false|changeme|example|xxx)"
)


# An unquoted value that is a call, subscript or attribute path is code that
# fetches a secret (`token = auth.removeprefix(...)`, `key = settings.api_key`),
# not the secret itself.
_CODE_REFERENCE = re.compile(r"[([{]|^(?!eyJ)[A-Za-z_]\w*(\.[A-Za-z_]\w*)+$")


def _mask_assignment(m: re.Match[str]) -> str:
    name, sep, quote, value = m.groups()
    if _NOT_A_SECRET.match(value) or (not quote and _CODE_REFERENCE.search(value)):
        return m.group(0)
    return f"{name}{sep}{quote}[REDACTED]{quote}"


_REDACTIONS = (
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[REDACTED PRIVATE KEY]"),
    (re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED AWS KEY ID]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"), "[REDACTED GITHUB TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{40,}\b"), "[REDACTED GITHUB TOKEN]"),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b"), "[REDACTED SLACK TOKEN]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), "[REDACTED API KEY]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "[REDACTED GOOGLE API KEY]"),
    (re.compile(r"(://[^/\s:@]+:)[^@\s/]+@"), r"\1[REDACTED]@"),
    (
        re.compile(
            r"""(?ix)
            \b([\w.-]*(?:password|passwd|secret|token|api[_-]?key|private[_-]?key|access[_-]?key)[\w.-]*)
            (\s*[:=]\s*)
            (["']?)([^\s"'#,;]{6,})\3
            """
        ),
        _mask_assignment,
    ),
)


def is_secret_path(path: str | Path) -> bool:
    name = PurePosixPath(str(path)).name
    if name in SECRET_FILE_ALLOW:
        return False
    return any(fnmatch.fnmatch(name, pattern) for pattern in SECRET_FILE_GLOBS)


def redact(text: str) -> tuple[str, bool]:
    """Mask secret-looking values. Returns the new text and whether anything changed."""
    out = text
    for pattern, replacement in _REDACTIONS:
        out = pattern.sub(replacement, out)
    return out, out != text


class OutsideRepoError(ValueError):
    pass


def resolve_in_repo(repo: Path, path: str | Path) -> Path:
    """Resolve `path` (absolute or relative to the repo) and require it to stay inside the repo.

    Symlinks are followed before the check, so a link pointing at /etc/passwd
    is rejected even though the link itself lives in the repo.
    """
    root = repo.resolve()
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    if resolved != root and root not in resolved.parents:
        raise OutsideRepoError(f"{path} is outside the repository under review")
    return resolved


# git subcommands that only read. Anything that writes refs, the index, the
# worktree or config (branch, tag, remote, config, checkout, ...) is left out.
GIT_READ_SUBCOMMANDS = frozenset(
    {
        "log",
        "show",
        "ls-files",
        "ls-tree",
        "rev-parse",
        "rev-list",
        "shortlog",
        "blame",
        "describe",
        "status",
        "diff",
        "cat-file",
        "for-each-ref",
        "count-objects",
    }
)
# Flags that would write files or run external programs.
_GIT_BLOCKED_PREFIXES = ("--output", "--ext-diff", "--textconv", "--exec", "--open-files-in-pager", "--upload-pack", "-O")


def check_git_args(args: list[str]) -> str | None:
    """Return an error message if `git <args>` is not a permitted read-only command."""
    if not args:
        return "no git subcommand given"
    sub = args[0]
    if sub not in GIT_READ_SUBCOMMANDS:
        return f"git {sub} is not allowed; permitted subcommands: {', '.join(sorted(GIT_READ_SUBCOMMANDS))}"
    for arg in args[1:]:
        if any(arg.startswith(p) for p in _GIT_BLOCKED_PREFIXES):
            return f"git flag {arg} is not allowed"
        if is_secret_path(arg.split(":")[-1]) and sub in {"show", "cat-file", "blame", "diff"}:
            return f"{arg} may contain secrets; note that it exists instead of reading it"
    return None


def git_command(repo: Path, args: list[str]) -> list[str]:
    """Build an argv for a read-only git call that cannot be hijacked by repo config."""
    return [
        "git",
        "--no-pager",
        "-c", "core.fsmonitor=false",
        "-c", "core.hooksPath=/dev/null",
        "-c", f"safe.directory={repo.resolve()}",
        "-C", str(repo),
        *args,
    ]
