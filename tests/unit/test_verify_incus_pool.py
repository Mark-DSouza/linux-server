"""The verify check "incus: storage pool is a btrfs loop file", run with fake `incus` and `stat` commands."""

import json

import pytest
from verify_check import answer, run_check

NAME = "incus: storage pool is a btrfs loop file"
IMAGE = "/var/lib/incus/disks/default.img"
GIB_300 = 322122547200
GIB_20 = 21474836480


def pool(size, driver="btrfs", source=IMAGE):
    return json.dumps({"driver": driver, "config": {"size": size, "source": source}})


# case: (the pool, its file's size and blocks in use, the settings changed), and whether the check passes
CASES = {
    "the live server's pool": ((pool("300GiB"), GIB_300, 1000, {}), True),
    "smaller than the setting": ((pool("20GiB"), GIB_20, 1000, {}), False),
    "a smaller setting": ((pool("20GiB"), GIB_20, 1000, {"incus_pool_size": "20GiB"}), True),
    "larger than a smaller setting": ((pool("300GiB"), GIB_300, 1000, {"incus_pool_size": "20GiB"}), False),
    "the file is smaller than the pool says": ((pool("300GiB"), GIB_20, 1000, {}), False),
    "the file isn't sparse": ((pool("300GiB"), GIB_300, GIB_300 // 512, {}), False),
    "another driver": ((pool("300GiB", driver="dir"), GIB_300, 1000, {}), False),
    "a disk of its own": ((pool("300GiB", source="/dev/sdb"), GIB_300, 1000, {}), False),
}


@pytest.fixture(scope="module")
def passed(tmp_path_factory):
    """Whether the check passes, by case."""
    cases = [
        ({"incus": answer("query /1.0/storage-pools/default", incus),
          "stat": answer(f"-c %s %b %B {IMAGE}", f"{size} {blocks} 512")}, settings)
        for (incus, size, blocks, settings), _ in CASES.values()
    ]
    return dict(zip(CASES, run_check(tmp_path_factory.mktemp("pool"), NAME, cases), strict=True))


@pytest.mark.parametrize("case", CASES)
def test_check(passed, case):
    assert passed[case] is CASES[case][1]
