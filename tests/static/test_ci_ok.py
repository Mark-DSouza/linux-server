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
