"""roles/base/files/homeserver-watchdog.sh: which driver it picks, and that nothing is left running that systemd doesn't feed.

`modprobe` and `busctl` are fakes that act on a made-up /sys/class/watchdog, as the
kernel and systemd do on the real one. tests/integration/base does it with a real
driver.
"""

import os
import subprocess

import pytest
from render import REPO

SCRIPT = REPO / "roles/base/files/homeserver-watchdog.sh"
TIMEOUT = 180

# Loads or unloads a driver. Files in the test's directory say what goes wrong:
#   absent-<driver>   it can't be loaded
#   nothing-<driver>  it loads, and finds no hardware
#   stuck             the driver in use can't be unloaded
MODPROBE = """
cd "$SERVER"
if [ "$1" = -r ]; then
  [ ! -e stuck ] || exit 1
  [ -e sys/watchdog0 ] || exit 0
  [ "$(cat loaded)" = "$2" ] || exit 0
  # The kernel refuses while someone has the device open.
  [ "$(cat sys/watchdog0/state)" = inactive ] || { echo "modprobe: FATAL: Module $2 is in use." >&2; exit 1; }
  rm -r sys/watchdog0 loaded
  exit
fi
[ ! -e "absent-$1" ] || { echo "modprobe: ERROR: could not insert '$1': No such device" >&2; exit 1; }
[ ! -e "nothing-$1" ] && [ ! -e sys/watchdog0 ] || exit 0
mkdir -p sys/watchdog0 "modules/$1"
echo "$1" >loaded
echo inactive >sys/watchdog0/state
echo 60 >sys/watchdog0/timeout
if [ "$1" = softdog ]; then
  echo "Software Watchdog" >sys/watchdog0/identity
else
  echo "Some hardware" >sys/watchdog0/identity
  mkdir -p sys/watchdog0/device/driver
  ln -s "$PWD/modules/$1" sys/watchdog0/device/driver/module
fi
"""
# systemd's own setting: 0 stops the watchdog and closes it, anything else opens and feeds it.
#   unopenable        systemd can't open the device
#   slow              only its third attempt succeeds
BUSCTL = """
cd "$SERVER"
[ "$1 $2 $3 $4 $5 $6" = "set-property org.freedesktop.systemd1 /org/freedesktop/systemd1 \
org.freedesktop.systemd1.Manager RuntimeWatchdogUSec t" ] || exit 64
echo "$7" >setting
[ -e sys/watchdog0 ] || exit 0
if [ "$7" = 0 ]; then echo inactive >sys/watchdog0/state; exit; fi
[ ! -e unopenable ] || exit 0
if [ -e slow ]; then
  echo . >>slow
  [ "$(wc -l <slow)" -ge 3 ] || exit 0
fi
echo active >sys/watchdog0/state
echo $(($7 / 1000000)) >sys/watchdog0/timeout
"""


class Server:
    def __init__(self, root):
        self.root = root
        (root / "sys").mkdir()
        (root / "bin").mkdir()
        for name, script in {"modprobe": MODPROBE, "busctl": BUSCTL, "sleep": ""}.items():
            (root / "bin" / name).write_text(f"#!/bin/bash\n{script}\n")
            (root / "bin" / name).chmod(0o755)

    def set(self, *files):
        for name in files:
            (self.root / name).touch()

    def run(self, *arguments):
        env = os.environ | {
            "SERVER": str(self.root),
            "WATCHDOG_SYSFS": str(self.root / "sys"),
            "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
        }
        return subprocess.run([SCRIPT, *map(str, arguments)], env=env, text=True, check=False, capture_output=True, timeout=30)

    def start(self, driver):
        return self.run("start", driver, TIMEOUT)

    @property
    def watchdog(self):
        """(driver, state, timeout) of the watchdog, or None without one."""
        if not (self.root / "sys/watchdog0").exists():
            return None
        return ((self.root / "loaded").read_text().strip(),
                *((self.root / "sys/watchdog0" / name).read_text().strip() for name in ("state", "timeout")))

    @property
    def fed_every(self):
        return (self.root / "setting").read_text().strip()


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path)


def test_systemd_feeds_the_chosen_driver(server):
    result = server.start("sp5100_tco")
    assert result.returncode == 0, result.stderr
    assert server.watchdog == ("sp5100_tco", "active", "180")


@pytest.mark.parametrize("problem", ["absent-sp5100_tco", "nothing-sp5100_tco"])
def test_the_software_watchdog_replaces_a_driver_that_gives_none(server, problem):
    server.set(problem)
    result = server.start("sp5100_tco")
    assert result.returncode == 0, result.stderr
    assert "sp5100_tco gives no watchdog here, so softdog takes its place" in result.stderr
    assert server.watchdog == ("softdog", "active", "180")


@pytest.mark.parametrize("problems", [("absent-sp5100_tco", "absent-softdog"), ("unopenable",)])
def test_without_a_working_watchdog_it_fails_and_leaves_none_running(server, problems):
    server.set(*problems)
    result = server.start("sp5100_tco")
    assert result.returncode == 1
    assert "No watchdog is running" in result.stderr
    assert server.watchdog is None or server.watchdog[1] == "inactive"
    assert server.fed_every == "0"


def test_it_waits_for_systemd_to_open_the_watchdog(server):
    """systemd tries at most every 5 seconds."""
    server.set("slow")
    assert server.start("softdog").returncode == 0
    assert server.watchdog == ("softdog", "active", "180")


def test_stop_turns_the_watchdog_off(server):
    server.start("sp5100_tco")
    result = server.run("stop")
    assert (result.returncode, result.stderr) == (0, "")
    assert server.watchdog is None
    assert server.fed_every == "0"


def test_stop_without_a_watchdog(server):
    assert server.run("stop").returncode == 0


@pytest.mark.parametrize(("old", "new"), [("softdog", "sp5100_tco"), ("sp5100_tco", "softdog")])
def test_another_driver_in_use_is_replaced(server, old, new):
    """As when the boot files, or something else, loaded one before this ran."""
    server.start(old)
    result = server.start(new)
    assert result.returncode == 0, result.stderr
    assert server.watchdog == (new, "active", "180")


def test_a_watchdog_that_cannot_be_unloaded_is_fed(server):
    """Some can't be stopped once they run. Not feeding one of those would restart the server."""
    server.start("softdog")
    server.set("stuck")
    result = server.start("sp5100_tco")
    assert result.returncode == 0, result.stderr
    assert server.watchdog == ("softdog", "active", "180")
    assert "softdog can't be unloaded and stays in use" in result.stderr


@pytest.mark.parametrize("arguments", [(), ("start",), ("start", "softdog"), ("start", "softdog", "0"), ("restart",)])
def test_wrong_arguments_change_nothing(server, arguments):
    assert server.run(*arguments).returncode == 2
    assert server.watchdog is None
    assert not (server.root / "setting").exists()
