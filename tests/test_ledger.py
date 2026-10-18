import hashlib
import json

import pytest

from evidence_agent.ledger import EvidenceError, RepoSnapshot


def test_record_file_hashes_original_and_redacts_excerpt(ledger, repo):
    item = ledger.record_file(["ENG-05"], "app/config.py", 2, 4, "Secrets in config")
    original = b"".join((repo / "app/config.py").read_bytes().splitlines(keepends=True)[1:4])
    assert item.id == "EV-0001"
    assert item.content_sha256 == hashlib.sha256(original).hexdigest()
    assert item.file_sha256 == hashlib.sha256((repo / "app/config.py").read_bytes()).hexdigest()
    assert item.redacted
    assert "hunter2" not in item.excerpt and 'os.environ["DB_PASSWORD"]' in item.excerpt


def test_record_file_clamps_end_line(ledger):
    item = ledger.record_file(["ENG-01"], ".github/CODEOWNERS", 1, 50, "Owners")
    assert item.end_line == 2


@pytest.mark.parametrize(
    "path,start,end,control_ids,message",
    [
        (".env", 1, 1, ["ENG-05"], "secrets"),
        ("../x", 1, 1, ["ENG-05"], "outside"),
        ("escape", 1, 1, ["ENG-05"], "outside"),
        ("app", 1, 1, ["ENG-05"], "not a file"),
        ("README.md", 5, 6, ["ENG-05"], "only 1 lines"),
        ("README.md", 2, 1, ["ENG-05"], "line range"),
        ("README.md", 1, 1, ["ENG-99"], "unknown control"),
        ("README.md", 1, 1, [], "at least one"),
    ],
)
def test_record_file_rejects(ledger, path, start, end, control_ids, message):
    with pytest.raises(EvidenceError, match=message):
        ledger.record_file(control_ids, path, start, end, "x")
    assert ledger.items == []


def test_record_command_stores_artifact(ledger):
    item = ledger.record_command(["ENG-05"], ["ls-files", ".env"], ".env is tracked")
    artifact = (ledger.out_dir / item.artifact).read_text()
    assert item.exit_code == 0
    assert artifact.strip() == ".env"
    assert item.output_sha256 == hashlib.sha256(artifact.encode()).hexdigest()


def test_record_command_rejects_writes(ledger):
    with pytest.raises(EvidenceError):
        ledger.record_command(["ENG-01"], ["tag", "v9"], "x")


def test_ledger_jsonl_and_coverage(ledger):
    a = ledger.record_file(["ENG-01"], ".github/CODEOWNERS", 1, 2, "Owners")
    b = ledger.record_file(["ENG-02", "ENG-09"], ".github/workflows/ci.yml", 1, 10, "CI")
    rows = [json.loads(line) for line in (ledger.out_dir / "ledger.jsonl").read_text().splitlines()]
    assert [r["id"] for r in rows] == [a.id, b.id] == ["EV-0001", "EV-0002"]
    cov = ledger.coverage()
    assert cov["ENG-01"] == ["EV-0001"] and cov["ENG-09"] == ["EV-0002"] and cov["ENG-14"] == []


def test_snapshot(repo):
    snap = RepoSnapshot.capture(repo)
    assert len(snap.head_commit) == 40 and snap.branch == "main" and snap.dirty is False
    (repo / "README.md").write_text("changed\n")
    assert RepoSnapshot.capture(repo).dirty is True
