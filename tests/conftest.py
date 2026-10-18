import os
import subprocess
from pathlib import Path

import pytest

from evidence_agent.controls import load_catalog
from evidence_agent.ledger import EvidenceLedger

FILES = {
    "README.md": "# Demo service\n",
    ".github/CODEOWNERS": "* @acme/platform\n/infra/ @acme/sre\n",
    ".github/workflows/ci.yml": (
        "name: ci\n"
        "on: [pull_request]\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - run: pytest\n"
    ),
    "app/config.py": (
        "import os\n"
        "db_password = os.environ[\"DB_PASSWORD\"]\n"
        "admin_password = \"hunter2hunter2\"\n"
        "AWS_KEY = \"AKIAIOSFODNN7EXAMPLE\"\n"
    ),
    "infra/main.tf": (
        'resource "aws_security_group_rule" "ssh" {\n'
        '  type        = "ingress"\n'
        "  from_port   = 22\n"
        "  to_port     = 22\n"
        '  cidr_blocks = ["0.0.0.0/0"]\n'
        "}\n"
    ),
    ".env": "STRIPE_KEY=sk_test_not_a_real_key\n",
    ".env.example": "STRIPE_KEY=\n",
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel, content in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    (root / "escape").symlink_to("/etc/hostname")
    env = {**os.environ, "GIT_AUTHOR_NAME": "Dev", "GIT_AUTHOR_EMAIL": "dev@example.com",
           "GIT_COMMITTER_NAME": "Dev", "GIT_COMMITTER_EMAIL": "dev@example.com"}
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "initial"]):
        subprocess.run(["git", "-C", str(root), *cmd], check=True, env=env)
    return root


@pytest.fixture
def controls():
    return load_catalog()


@pytest.fixture
def ledger(repo: Path, tmp_path: Path, controls) -> EvidenceLedger:
    return EvidenceLedger(repo, tmp_path / "out", frozenset(c.id for c in controls))
