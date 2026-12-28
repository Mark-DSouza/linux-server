"""The verify checks of the watchdog and of the restart after a panic, run with fake commands."""

import pytest
from verify_check import answer, run_check

FED = "host: systemd feeds a watchdog, also after a boot"
DRIVER = "host: the watchdog's driver is"
PANIC = "host: the server restarts after a kernel panic"
NEVER = 2**64 - 1  # systemd's "never"
UPTIME = 9000


def fed(*, state="active", timeout=180, fed_at=UPTIME - 60, enabled="enabled", waits=0, timer="running", service="active"):
    """The server's answers. For the first `waits` sleeps the watchdog isn't running yet. After two, the timer starts it."""
    ping = fed_at if fed_at == NEVER else fed_at * 10**6
    return {
        "systemctl": f"""slept=$(cat "$(dirname "$0")/slept" 2>/dev/null | wc -l)
case "$*" in
'is-enabled homeserver-watchdog.timer') echo {enabled}; [ {enabled} = enabled ] ;;
'show -P ActiveState homeserver-watchdog.service') if [ "$slept" -ge {waits} ]; then echo {service}
  elif [ "$slept" = 2 ]; then echo activating; else echo inactive; fi ;;
'show -P SubState homeserver-watchdog.timer') [ "$slept" -lt {waits} ] && [ "$slept" != 2 ] && echo waiting || echo {timer} ;;
'show -P WatchdogLastPingTimestampMonotonic') echo {ping} ;;
*) misused ;;
esac""",
        # More sleeps than expected fail the check.
        "sleep": f"""echo . >>"$(dirname "$0")/slept"; [ "$(wc -l <"$(dirname "$0")/slept")" -le {waits} ]""",
        "cat": f"""case "$*" in
/sys/class/watchdog/watchdog0/state) {f"echo {state}" if state else "exit 1"} ;;
/sys/class/watchdog/watchdog0/timeout) {f"echo {timeout}" if state else "exit 1"} ;;
/proc/uptime) echo "{UPTIME}.12 30000.00" ;;
*/slept) exec /bin/cat "$1" ;;
*) misused ;;
esac""",
    }


FED_CASES = {
    "systemd feeds it": (fed(), True),
    "just after a boot, once its timer has started it": (fed(waits=3), True),
    "just after it was installed, soon after a boot": (fed(timer="waiting"), True),
    "it was turned off by hand": (fed(state=None, timer="elapsed", service="inactive"), False),
    "there is no watchdog": (fed(state=None), False),
    "nothing has opened it": (fed(state="inactive"), False),
    "something else feeds it": (fed(fed_at=NEVER), False),
    "systemd stopped feeding it": (fed(fed_at=UPTIME - 200), False),
    "a busy server could reach its timeout": (fed(timeout=60, fed_at=UPTIME - 10), False),
    "a boot doesn't start it": (fed(enabled="disabled"), False),
}


def driver(identity, module="", chosen="sp5100_tco"):
    device = "/sys/class/watchdog/watchdog0"
    return {
        "cat": answer(f"{device}/identity", identity) if identity else "exit 1",
        "readlink": answer(f"-f {device}/device/driver/module", f"/sys/module/{module}"),
    }, {"watchdog_driver": chosen}


DRIVER_CASES = {
    "the chosen hardware driver": (driver("SP5100 TCO timer", "sp5100_tco"), True),
    "the chosen software watchdog": (driver("Software Watchdog", chosen="softdog"), True),
    "the software watchdog took over": (driver("Software Watchdog"), False),
    "another hardware driver": (driver("iTCO_wdt", "iTCO_wdt"), False),
    "none": (driver(None), False),
}


def panic(now, at_boot):
    return {
        "sysctl": answer("-n kernel.panic", now),
        "systemd-analyze": answer("cat-config sysctl.d", at_boot),
    }


PANIC_CASES = {
    "now and after a boot": (panic("10", "# a comment\nkernel.panic=10"), True),
    "the last file wins": (panic("10", "kernel.panic = 0\nkernel.panic = 10"), True),
    "another file turns it off": (panic("10", "kernel.panic=10\nkernel.panic=0"), False),
    "not yet": (panic("0", "kernel.panic=10"), False),
    "not after a boot": (panic("10", "kernel.panic_on_oops=1"), False),
}


@pytest.fixture(scope="module")
def passed(tmp_path_factory):
    """Whether each check passes, by check and case."""
    results = {}
    for name, cases in {
        FED: {case: (commands, {}) for case, (commands, _) in FED_CASES.items()},
        DRIVER: {case: state for case, (state, _) in DRIVER_CASES.items()},
        PANIC: {case: (commands, {}) for case, (commands, _) in PANIC_CASES.items()},
    }.items():
        outcome = run_check(tmp_path_factory.mktemp("watchdog"), name, cases.values())
        results |= {(name, case): ok for case, ok in zip(cases, outcome, strict=True)}
    return results


@pytest.mark.parametrize(("name", "case", "wanted"), [
    (name, case, wanted)
    for name, cases in ((FED, FED_CASES), (DRIVER, DRIVER_CASES), (PANIC, PANIC_CASES))
    for case, (_, wanted) in cases.items()
])
def test_check(passed, name, case, wanted):
    assert passed[name, case] is wanted
