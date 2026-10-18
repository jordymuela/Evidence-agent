import pytest

from evidence_agent.safety import OutsideRepoError, check_git_args, is_secret_path, redact, resolve_in_repo


@pytest.mark.parametrize("path", [".env", "config/.env.production", "deploy/id_rsa", "tls/server.key", "terraform.tfstate", "prod.tfvars"])
def test_secret_paths(path):
    assert is_secret_path(path)


@pytest.mark.parametrize("path", [".env.example", "src/env.py", "README.md", "keys.py", "infra/main.tf"])
def test_non_secret_paths(path):
    assert not is_secret_path(path)


def test_redact_masks_literals_but_keeps_env_lookups():
    text = 'admin_password = "hunter2hunter2"\ndb_password = os.environ["DB_PASSWORD"]\nkey = AKIAIOSFODNN7EXAMPLE\n'
    out, changed = redact(text)
    assert changed
    assert "hunter2" not in out and "AKIAIOSFODNN7EXAMPLE" not in out
    assert 'os.environ["DB_PASSWORD"]' in out


@pytest.mark.parametrize(
    "line",
    [
        'token = authorization.removeprefix("Bearer ")',
        "api_key = settings.stripe_api_key",
        'secret = vault.read("payments")',
    ],
)
def test_redact_keeps_code_that_fetches_secrets(line):
    assert redact(line) == (line, False)


@pytest.mark.parametrize(
    "line,secret",
    [
        ("password: hunter2hunter2", "hunter2hunter2"),
        ('webhook_secret = "whsec_live_9f8e7d6c5b4a3210"', "whsec_live"),
        ("auth_token: eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl", "eyJzdWIi"),
    ],
)
def test_redact_masks_literal_secrets(line, secret):
    out, changed = redact(line)
    assert changed and secret not in out


def test_redact_url_credentials():
    out, changed = redact("https://deploy:s3cr3tpass@github.com/acme/app.git")
    assert changed and "s3cr3tpass" not in out and "github.com/acme/app.git" in out


def test_redact_leaves_clean_text_alone():
    assert redact("timeout = 30\n") == ("timeout = 30\n", False)


def test_resolve_rejects_escapes(repo):
    with pytest.raises(OutsideRepoError):
        resolve_in_repo(repo, "../outside.txt")
    with pytest.raises(OutsideRepoError):
        resolve_in_repo(repo, "/etc/passwd")
    with pytest.raises(OutsideRepoError):
        resolve_in_repo(repo, "escape")  # symlink to /etc/hostname
    assert resolve_in_repo(repo, "app/config.py") == (repo / "app/config.py").resolve()


@pytest.mark.parametrize(
    "args",
    [
        ["log", "--merges", "-n", "5"],
        ["ls-files"],
        ["show", "HEAD:README.md"],
        ["for-each-ref", "refs/tags"],
    ],
)
def test_git_allows_reads(args):
    assert check_git_args(args) is None


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["commit", "-m", "x"],
        ["branch", "-D", "main"],
        ["config", "--list"],
        ["-c", "core.pager=sh", "log"],
        ["log", "--output=/tmp/x"],
        ["diff", "--ext-diff"],
        ["show", "HEAD:.env"],
    ],
)
def test_git_blocks_writes_and_secrets(args):
    assert check_git_args(args) is not None
