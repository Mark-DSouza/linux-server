"""The verify checks of the purge, run with fake commands."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from verify_check import answer, run_check

GONE = "purge: the packages that the server doesn't use are gone"
KEPT = "purge: an automatic clean-up would keep the packages that the server needs"
MEMORY = "purge: no memory is reserved for crash dumps"
DRIVER = "purge: only the graphics driver that the screen uses is loaded"
FIRMWARE = "purge: fwupd finds the EFI partition, which firmware updates need"

SETTINGS = {"purge_packages": ["snapd", "bolt"], "keep_packages": ["lvm2", "fwupd"]}


def installed(*states):
    """`dpkg-query`, which fails with 1 if it doesn't know one of the packages, such as snapd here."""
    lines = "\n".join(states)
    return {"dpkg-query": f"case \"$*\" in *'-- snapd bolt') ;; *) misused ;; esac\necho '{lines}'\n"
                          "echo 'no packages found matching snapd' >&2; exit 1"}


def clean_up(manual, *removed, status=0):
    """`apt-mark` and the simulated `apt-get autoremove`."""
    lines = "\n".join(f"Remv {name} [1.0]" for name in removed)
    return {"apt-mark": answer("showmanual lvm2 fwupd", "\n".join(manual)),
            "apt-get": answer("--simulate autoremove", f"Reading package lists...\n{lines}", status)}


def modules(*names):
    lines = "\n".join(f"{name} 1 0" for name in names)
    return {"lsmod": answer("", f"Module Size Used by\n{lines}")}


def firmware(plugins, status=0):
    return {"fwupdmgr": answer("get-plugins --json --no-metadata-check --no-remote-check", plugins, status)}


UEFI = '{"Plugins": [{"Name": "ata", "Flags": ["ready"]}, {"Name": "uefi_capsule", "Flags": [%s]}]}'

# case: (the check, the fake commands), and whether it passes
CASES = {
    "gone, and one never known": ((GONE, installed("not-installed bolt")), True),
    "one is still there": ((GONE, installed("installed bolt")), False),
    "one left its configuration": ((GONE, installed("config-files bolt")), False),

    "kept, others would go": ((KEPT, clean_up(["fwupd", "lvm2"], "tcl", "libfwupd3")), True),
    "one isn't marked": ((KEPT, clean_up(["fwupd"])), False),
    "one would go": ((KEPT, clean_up(["fwupd", "lvm2"], "tcl", "lvm2")), False),
    "the simulation fails": ((KEPT, clean_up(["fwupd", "lvm2"], status=100)), False),

    "no memory reserved": ((MEMORY, {"cat": answer("/sys/kernel/kexec_crash_size", "0")}), True),
    "320 MB reserved": ((MEMORY, {"cat": answer("/sys/kernel/kexec_crash_size", "335544320")}), False),

    "only radeon": ((DRIVER, modules("radeon", "ttm")), True),
    "both drivers": ((DRIVER, modules("amdgpu", "radeon")), False),
    "no driver": ((DRIVER, modules("ttm")), False),

    "fwupd finds it": ((FIRMWARE, firmware(UEFI % '"ready"')), True),
    # As without udisks2 (fwupd 2.1.1, fu-uefi-dbx-plugin.c).
    "fwupd doesn't find it": ((FIRMWARE, firmware(UEFI % '"clear-updatable", "esp-not-found"')), False),
    "fwupd has no UEFI plugin": ((FIRMWARE, firmware('{"Plugins": [{"Name": "ata", "Flags": ["ready"]}]}')), False),
    "fwupd doesn't answer": ((FIRMWARE, firmware("Failed to connect to daemon", 1)), False),
}


@pytest.fixture(scope="module")
def passed(tmp_path_factory):
    """Whether the check passes, by case."""
    checks = (GONE, KEPT, MEMORY, DRIVER, FIRMWARE)
    # Made one by one: mktemp can't be used from several threads.
    roots = {check: tmp_path_factory.mktemp("purge") for check in checks}

    def run(check):
        cases = {case: (commands, SETTINGS) for case, ((name, commands), _) in CASES.items() if name == check}
        return zip(cases, run_check(roots[check], check, list(cases.values())), strict=True)

    # At the same time: each check is a playbook run of its own.
    with ThreadPoolExecutor() as pool:
        return {case: result for results in pool.map(run, checks) for case, result in results}


@pytest.mark.parametrize("case", CASES)
def test_check(passed, case):
    assert passed[case] is CASES[case][1]
