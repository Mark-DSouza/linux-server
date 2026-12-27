"""tests/ci-ok, the verdict of the final CI job, fed GitHub's `needs` object."""

import json

import pytest


def needs(**results):
    return json.dumps({job: {"result": result, "outputs": {}} for job, result in results.items()})


def test_green_when_every_job_succeeded(run):
    assert run("ci-ok", input=needs(static="success", unit="success")).returncode == 0


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped"])
def test_red_when_any_job_did_not_succeed(run, result):
    verdict = run("ci-ok", input=needs(static="success", unit=result))
    assert verdict.returncode == 1
    assert f"unit: {result}" in verdict.stdout


@pytest.mark.parametrize("text", ["", "{}", "null", "not json"])
def test_red_when_there_is_nothing_to_judge(run, text):
    assert run("ci-ok", input=text).returncode != 0


# --- The upgrade test, which has nothing to start from until main has CI support

BRANCH = {"GITHUB_REF": "refs/heads/ticket/1-thing"}


def upgrade(result="success", **outputs):
    return json.dumps({"static": {"result": "success", "outputs": {}}, "upgrade": {"result": result, "outputs": outputs}})


@pytest.fixture
def main_before_ci(repo):
    repo("site.yml", "1")
    repo.git("update-ref", "refs/remotes/origin/main", "main")


@pytest.fixture
def main_with_ci(repo):
    repo("tests/target/apply", "1")
    repo.git("update-ref", "refs/remotes/origin/main", "main")


def test_green_when_the_upgrade_was_tested(run, main_with_ci):
    assert run("ci-ok", input=upgrade(outcome="test"), env=BRANCH).returncode == 0


def test_green_when_main_has_no_ci_support_to_upgrade_from(run, main_before_ci):
    verdict = run("ci-ok", input=upgrade(outcome="skip"), env=BRANCH)
    assert verdict.returncode == 0, verdict.stdout
    assert "upgrade: skipped" in verdict.stdout


def test_red_when_the_upgrade_is_skipped_although_main_has_ci_support(run, main_with_ci):
    verdict = run("ci-ok", input=upgrade(outcome="skip"), env=BRANCH)
    assert verdict.returncode == 1
    assert "upgrade: skipped" in verdict.stdout


def test_red_when_the_skip_cannot_be_confirmed(run, repo):
    repo("site.yml", "1")  # no origin/main
    assert run("ci-ok", input=upgrade(outcome="skip"), env=BRANCH).returncode == 1


@pytest.mark.parametrize("outputs", [{}, {"outcome": ""}, {"outcome": "other"}])
def test_red_when_the_upgrade_job_does_not_say_what_it_did(run, main_before_ci, outputs):
    assert run("ci-ok", input=upgrade(**outputs), env=BRANCH).returncode == 1


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped"])
def test_red_when_the_upgrade_job_did_not_succeed_whatever_it_says(run, main_before_ci, result):
    assert run("ci-ok", input=upgrade(result, outcome="skip"), env=BRANCH).returncode == 1
