"""roles/loadtest/files/homeserver-loadtest/measure: what a load test knows about the server.

It reads the files that the laptop had on 2026-12-28, below another root, and a second later the same files after some work.
"""

import json
import os
import subprocess
import sys

import pytest
from render import REPO

MEASURE = REPO / "roles/loadtest/files/homeserver-loadtest/measure"
BEFORE = {
    "proc/stat": "cpu  51598 1518 47918 32703735 353816 0 1587 0 0 0\ncpu0 12899 379 11979 8175933 88454 0 396 0 0 0\n",
    "proc/meminfo": "MemTotal:        3119844 kB\nMemFree:          244000 kB\nMemAvailable:    2170880 kB\n",
    "proc/pressure/memory": "some avg10=0.00 avg60=0.00 avg300=0.00 total=362044\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=332790\n",
    "proc/self/mountinfo": "34 48 0:29 / /run rw,nosuid,nodev shared:13 - tmpfs tmpfs rw,size=623972k\n"
                           "48 1 252:0 / / rw,relatime shared:1 - ext4 /dev/mapper/ubuntu--vg-ubuntu--lv rw\n"
                           "63 48 8:2 / /boot rw,relatime shared:100 - ext4 /dev/sda2 rw\n",
    "sys/dev/block/252:0/stat": "   28297  0  3704322  1119986  183846  0  6537312 25900216  0  5385455 27020202  0 0 0 0 0 0\n",
    "sys/class/hwmon/hwmon2/name": "fam15h_power\n",
    "sys/class/hwmon/hwmon3/name": "k10temp\n",
    "sys/class/hwmon/hwmon3/temp1_input": "57500\n",
    "sys/class/hwmon/hwmon4/name": "radeon\n",
    "sys/class/hwmon/hwmon4/temp1_input": "95000\n",
}


@pytest.fixture
def laptop(tmp_path):
    def write(files):
        for path, content in files.items():
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / path).write_text(content)
        return tmp_path

    write(BEFORE)
    return write


def start(root, *arguments):
    return subprocess.Popen(
        [sys.executable, "-B", str(MEASURE), *arguments], env=os.environ | {"LOADTEST_ROOT": str(root)},
        text=True, stdout=subprocess.PIPE)


def test_one_measurement(laptop):
    run = start(laptop({"run/homeserver-loadtest/ssh-login": "0.672\n"}), "--once")
    m = json.loads(run.communicate(timeout=20)[0])
    assert m["cpu_temp_c"] == 57.5
    assert m["disk_written"] == 6537312 * 512
    assert m["memory_available"] == 2170880 * 1024
    assert m["ssh_login_s"] == 0.672
    assert 0 <= m["ssh_silent_s"] < 20
    assert m["disk_free"] > 0


def test_shares_are_of_the_time_between_two_measurements(laptop):
    root = laptop({})
    run = start(root)
    json.loads(run.stdout.readline())
    # 100 of 400 ticks idle or waiting for the disk.
    laptop({
        "proc/stat": "cpu  51798 1518 48018 32703785 353866 0 1587 0 0 0\n",
        "sys/dev/block/252:0/stat": BEFORE["sys/dev/block/252:0/stat"].replace("5385455", "99999999").replace("6537312", "6539360"),
        "proc/pressure/memory": BEFORE["proc/pressure/memory"].replace("362044", "999999999"),
    })
    m = json.loads(run.stdout.readline())
    run.kill()
    run.communicate()
    assert m["cpu_busy"] == 0.75
    # Never more than all the time.
    assert (m["disk_busy"], m["memory_waiting"]) == (1, 1)
    assert m["disk_written"] == 6539360 * 512


def test_a_server_without_these_sensors_and_logins(laptop):
    root = laptop({"run/homeserver-loadtest/ssh-login": ""})
    (root / "sys/class/hwmon/hwmon3/temp1_input").unlink()
    m = json.loads(start(root, "--once").communicate(timeout=20)[0])
    assert m["cpu_temp_c"] is None
    assert m["ssh_login_s"] is None
    assert m["ssh_silent_s"] < 20
