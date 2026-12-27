"""tests/starting-version, which picks the version that the upgrade test starts from."""

import pytest

SUPPORT = "tests/target/apply"
MAIN = "refs/heads/main"
BRANCH = "refs/heads/ticket/1-thing"


@pytest.fixture
def start(run):
    """The commit and outcome for a run of CI on this ref, or None if it failed."""

    def start(ref):
        result = run("starting-version", env={"GITHUB_REF": ref})
        if result.returncode:
            assert "outcome=" not in result.stdout
            return None
        lines = [line for line in result.stdout.splitlines() if line.startswith(("commit=", "outcome="))]
        return dict(line.split("=") for line in lines)

    return start


def push(repo):
    """main as it is now is also main on GitHub."""
    repo.git("update-ref", "refs/remotes/origin/main", "main")
    return repo.git("rev-parse", "main")


def test_a_branch_starts_from_main(repo, start):
    repo(SUPPORT, "1")
    repo("site.yml", "1")
    main = push(repo)
    repo.git("checkout", "-b", "ticket/1-thing")
    repo("site.yml", "2")
    repo("site.yml", "3")
    assert start(BRANCH) == {"commit": main, "outcome": "test"}


def test_main_starts_from_its_previous_commit(repo, start):
    repo(SUPPORT, "1")
    previous = push(repo)
    repo("site.yml", "1")
    push(repo)
    assert start(MAIN) == {"commit": previous, "outcome": "test"}


def test_main_starts_from_before_the_merge_not_from_the_merged_branch(repo, start):
    repo(SUPPORT, "1")
    previous = push(repo)
    repo.git("checkout", "-b", "ticket/1-thing")
    repo("site.yml", "1")
    repo.git("checkout", "main")
    repo.git("merge", "--no-ff", "ticket/1-thing")
    push(repo)
    assert start(MAIN) == {"commit": previous, "outcome": "test"}


def test_a_version_from_before_ci_is_skipped(repo, start):
    repo("site.yml", "1")
    main = push(repo)
    repo.git("checkout", "-b", "ticket/1-thing")
    repo(SUPPORT, "1")
    assert start(BRANCH) == {"commit": main, "outcome": "skip"}


def test_a_version_that_lost_its_ci_support_is_not_skipped(repo, start):
    repo("site.yml", "1")
    repo(SUPPORT, "1")
    repo.git("rm", SUPPORT)
    repo.git("commit", "-m", "remove it")
    push(repo)
    repo.git("checkout", "-b", "ticket/1-thing")
    assert start(BRANCH)["outcome"] == "test"


def test_ci_support_lost_in_a_merge_is_not_skipped(repo, start):
    repo("site.yml", "1")
    repo.git("checkout", "-b", "with-ci")
    repo(SUPPORT, "1")
    repo.git("checkout", "main")
    repo("README.md", "1")
    repo.git("merge", "--strategy=ours", "with-ci")
    push(repo)
    repo.git("checkout", "-b", "ticket/1-thing")
    assert start(BRANCH)["outcome"] == "test"


# --- No answer is a failure, never a skip

def test_a_branch_without_main_fails(repo, start):
    repo("site.yml", "1")
    assert start(BRANCH) is None


def test_main_without_a_previous_commit_fails(repo, start):
    repo("site.yml", "1")
    push(repo)
    assert start(MAIN) is None


def test_a_checkout_without_the_history_fails(repo, start, tmp_path):
    repo("site.yml", "1")
    repo("site.yml", "2")
    push(repo)
    (tmp_path / ".git" / "shallow").write_text(repo.git("rev-parse", "main^") + "\n")
    assert start(BRANCH) is None
    assert start(MAIN) is None


def test_a_history_that_cannot_be_read_fails(repo, start, tmp_path):
    repo("site.yml", "1")
    first = push(repo)
    repo("site.yml", "2")
    push(repo)
    (tmp_path / ".git" / "objects" / first[:2] / first[2:]).unlink()
    assert start(BRANCH) is None


def test_an_unknown_ref_fails(repo, start):
    repo("site.yml", "1")
    push(repo)
    assert start("") is None
