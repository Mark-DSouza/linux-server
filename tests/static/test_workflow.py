"""The check on the rules every job in the CI workflow has to follow."""

import pytest
import yaml

CHECK = "checks/static/workflow"
SHA = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture
def check(repo, run):
    """Check a valid two-job workflow after change(workflow) has edited it."""

    def check(change=lambda workflow: None, action=None):
        workflow = {
            "on": {"push": {"branches": ["**"]}},
            "permissions": {"contents": "read"},
            "jobs": {
                "static": {
                    "runs-on": "ubuntu-26.04",
                    "timeout-minutes": 5,
                    "steps": [{"uses": f"actions/checkout@{SHA}"}, {"run": "true"}],
                },
                "ci-ok": {
                    "if": "always()",
                    "needs": ["static"],
                    "runs-on": "ubuntu-26.04",
                    "timeout-minutes": 5,
                    "steps": [{"run": "true"}],
                },
            },
        }
        change(workflow)
        repo(".github/workflows/ci.yml", yaml.safe_dump(workflow))
        if action:
            repo(".github/actions/tools/action.yml", yaml.safe_dump(action))
        return run(CHECK)

    return check


def test_a_valid_workflow_passes(check):
    result = check()
    assert result.returncode == 0, result.stdout


def test_a_job_that_ci_ok_does_not_wait_for_fails(check):
    result = check(lambda w: w["jobs"].update(unit=dict(w["jobs"]["static"])))
    assert result.returncode == 1
    assert "unit" in result.stdout


def test_ci_ok_must_always_run(check):
    assert check(lambda w: w["jobs"]["ci-ok"].pop("if")).returncode == 1


def test_an_action_pinned_by_tag_fails(check):
    def by_tag(w):
        w["jobs"]["static"]["steps"][0]["uses"] = "actions/checkout@v7"

    assert check(by_tag).returncode == 1


def test_an_action_pinned_by_tag_in_a_local_action_fails(check):
    steps = [{"uses": "actions/cache@v6"}]
    assert check(action={"runs": {"using": "composite", "steps": steps}}).returncode == 1


def test_a_local_action_needs_no_pin(check):
    result = check(lambda w: w["jobs"]["static"]["steps"].append({"uses": "./.github/actions/tools"}))
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("where", ["workflow", "job"])
def test_write_access_fails(check, where):
    def widen(w):
        target = w if where == "workflow" else w["jobs"]["static"]
        target["permissions"] = {"contents": "write"}

    assert check(widen).returncode == 1


def test_a_repository_secret_fails(check):
    def use_secret(w):
        w["jobs"]["static"]["env"] = {"KEY": "${{ secrets.KEY }}"}

    assert check(use_secret).returncode == 1


def test_another_runner_image_fails(check):
    assert check(lambda w: w["jobs"]["static"].update({"runs-on": "ubuntu-latest"})).returncode == 1


def test_a_job_without_a_time_limit_fails(check):
    assert check(lambda w: w["jobs"]["static"].pop("timeout-minutes")).returncode == 1


@pytest.mark.parametrize("where", ["job", "step"])
def test_continue_on_error_fails(check, where):
    def tolerate(w):
        job = w["jobs"]["static"]
        (job if where == "job" else job["steps"][1])["continue-on-error"] = True

    assert check(tolerate).returncode == 1
