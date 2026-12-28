"""The verify checks of the container total, run with fake `awk` and `incus` commands."""

import pytest
from verify_check import answer, run_check

TOTAL = "incus: the container total is the RAM minus the host reserve"
REFUSED = "incus: a container that doesn't fit in the container total is refused"

# case: (MiB of usable RAM, the total in Incus, the settings changed), and whether the check passes
TOTALS = {
    "the laptop": ((3046, "2022MiB", {}), True),
    "another reserve": ((3046, "2278MiB", {"host_reserve_memory": "768MiB"}), True),
    "the reserve changed since the role was applied": ((3046, "2022MiB", {"host_reserve_memory": "768MiB"}), False),
    "no total": ((3046, "", {}), False),
    "too high": ((3046, "3GiB", {}), False),
    "a new kernel uses a little more": ((3041, "2022MiB", {}), True),
    "the RAM changed": ((3366, "2022MiB", {}), False),
}

INIT = "init images:ubuntu/24.04 homeserver:verify-too-large --config limits.memory=1TiB"
ERROR = ("Error: Failed instance creation: Failed checking if instance creation allowed: "
         'Reached maximum aggregate value "2022MiB" for "limits.memory" in project "default"')
# case: (what `incus init` prints, its status), and whether the check passes
REFUSALS = {
    "refused": ((ERROR, 1), True),
    "created": (("Creating verify-too-large", 0), False),
    "another error": (("Error: The remote isn't reachable", 1), False),
}


@pytest.fixture(scope="module")
def total_passed(tmp_path_factory):
    cases = [
        ({"awk": answer("/^MemTotal:/ {print int($2 / 1024)} /proc/meminfo", str(ram)),
          "incus": answer("project get default limits.memory", total)}, settings)
        for (ram, total, settings), _ in TOTALS.values()
    ]
    return dict(zip(TOTALS, run_check(tmp_path_factory.mktemp("total"), TOTAL, cases), strict=True))


@pytest.mark.parametrize("case", TOTALS)
def test_total(total_passed, case):
    assert total_passed[case] is TOTALS[case][1]


@pytest.mark.parametrize("case", REFUSALS)
def test_refusal(tmp_path, case):
    (output, status), passes = REFUSALS[case]
    init = f"if [ \"$1\" = init ]; then\n{answer(INIT, output, status)}\nfi"
    delete = f"echo >>{tmp_path}/deleted\n{answer('delete --force homeserver:verify-too-large', '')}"
    settings = {"incus_client_bin": "incus"}
    assert run_check(tmp_path, REFUSED, [({"incus": f"{init}\n{delete}"}, settings)]) == [passes]
    # One that was created is deleted again.
    assert (tmp_path / "deleted").exists() is (status == 0)
