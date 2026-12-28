"""roles/base/files/purge-preview.sh: it lists what the purge would remove, and fails if that goes too far.

`apt-get` and `dpkg-query` are fakes. The simulation is what the laptop answered in December 2026, shortened.
tests/integration/base runs the role with the real ones.
"""

import subprocess

import pytest
from render import REPO

SCRIPT = REPO / "roles/base/files/purge-preview.sh"
METAPACKAGES = "ubuntu-server ubuntu-server-minimal"
ANSWER = """\
NOTE: This is only a simulation!
Reading package lists...
The following packages will be REMOVED:
  packagekit* snapd* software-properties-common* ubuntu-server* ubuntu-server-minimal*
Purg ubuntu-server-minimal [1.570.3]
Purg ubuntu-server [1.570.3]
Purg software-properties-common [0.120.1]
Purg packagekit [1.3.4-3ubuntu1.2]
Purg snapd [2.76.3+ubuntu26.04]
"""
INSTALLED = {"packagekit": "installed", "snapd": "installed", "software-properties-common": "installed"}


@pytest.fixture
def preview(tmp_path):
    """preview(packages): the script's result on a server with these packages, where apt gives this answer."""
    def preview(packages, answer=ANSWER, status=0, installed=INSTALLED):
        fakes = {
            # As the real one: it reports each package that it knows, and fails with 1 if it doesn't know one.
            "dpkg-query": "\n".join([
                'while [ "$1" != -- ]; do shift; done', "shift; status=0", "for package; do case $package in",
                *(f"{name}) echo '{state} {name}' ;;" for name, state in installed.items()),
                '*) echo "dpkg-query: no packages found matching $package" >&2; status=1 ;;', "esac; done", "exit $status"]),
            "apt-get": f'echo "$*" >>{tmp_path}/calls\ncat {tmp_path}/answer\nexit {status}',
        }
        (tmp_path / "answer").write_text(answer)
        for name, script in fakes.items():
            (tmp_path / name).write_text(f"#!/bin/bash\n{script}\n")
            (tmp_path / name).chmod(0o755)
        return subprocess.run(["bash", str(SCRIPT), packages, METAPACKAGES], env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
                              text=True, capture_output=True, check=False)

    preview.apt_calls = lambda: (tmp_path / "calls").read_text().splitlines() if (tmp_path / "calls").exists() else []
    return preview


def test_it_lists_the_packages_and_the_metapackages_that_go_along(preview):
    result = preview("packagekit software-properties-common snapd")
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [
        "ubuntu-server-minimal", "ubuntu-server", "software-properties-common", "packagekit", "snapd"]


def test_it_only_simulates(preview):
    preview("packagekit software-properties-common snapd")
    [call] = preview.apt_calls()
    assert call.startswith("--simulate purge ")


@pytest.mark.parametrize(("extra", "named"), [
    ("Purg lvm2 [2.03.31-2ubuntu3]", "lvm2"),
    # Without its configuration, and from another architecture.
    ("Remv libc6:i386 [2.43]", "libc6:i386"),
    # apt may also replace a package instead of leaving a dependency unmet.
    ("Inst syslog-ng-core (4.8 Ubuntu:26.04/resolute [amd64])", "syslog-ng-core"),
])
def test_an_unexpected_package_fails_and_is_named(preview, extra, named):
    result = preview("packagekit software-properties-common snapd", ANSWER + extra + "\n")
    assert result.returncode != 0
    assert named in result.stderr
    # Only that one.
    assert "snapd" not in result.stderr


def test_a_package_that_is_not_on_the_list_any_more_is_unexpected(preview):
    result = preview("packagekit snapd")
    assert result.returncode != 0
    assert "software-properties-common" in result.stderr


def test_packages_that_are_not_there_are_left_out(preview):
    """apt doesn't know every package on every server, and fails for one that it doesn't know."""
    result = preview("snapd kdump-tools bolt", "Purg snapd [2.76.3]\n",
                     installed={"snapd": "installed", "bolt": "not-installed"})
    assert (result.returncode, result.stdout) == (0, "snapd\n"), result.stderr
    assert preview.apt_calls() == ["--simulate purge -- snapd"]


def test_a_removed_package_whose_configuration_is_left_is_purged(preview):
    result = preview("bolt", "Purg bolt\n", installed={"bolt": "config-files"})
    assert (result.returncode, result.stdout) == (0, "bolt\n"), result.stderr


def test_nothing_to_purge_is_an_empty_list_without_asking_apt(preview):
    result = preview("snapd bolt", installed={"bolt": "not-installed"})
    assert (result.returncode, result.stdout) == (0, ""), result.stderr
    assert preview.apt_calls() == []


def test_a_failed_simulation_fails(preview):
    result = preview("snapd", "E: Unmet dependencies.\n", status=100)
    assert result.returncode != 0
    assert result.stdout == ""


def test_an_answer_that_it_does_not_understand_fails(preview):
    """Else a purge that would remove everything could pass as one that removes nothing."""
    result = preview("snapd", "Would purge snapd\n")
    assert result.returncode != 0
    assert "snapd" in result.stderr
