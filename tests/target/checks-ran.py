#!/usr/bin/env python3
"""checks-ran.py <tags> <verify.yml> <skipped-checks> <results> [<left out tags>]

Fail unless a verify run with these tags ran exactly the checks it should: all
that verify.yml has for the tags, except those listed in skipped-checks. A check
is a task that registers a check_<name> variable, as verify's summary has it.
Checks with a left out tag must not run: the test didn't apply what they check.
"""

import sys
from pathlib import Path

import yaml


def as_set(tags):
    return set(tags.split(",") if isinstance(tags, str) else tags)


def checks(tasks, tags):
    """Every check in these tasks, with its own and inherited tags."""
    for task in tasks:
        own = tags | as_set(task.get("tags", []))
        if task.get("register", "").startswith("check_"):
            yield task["register"], own
        for part in ("block", "rescue", "always"):
            yield from checks(task.get(part, []), own)


def main(tags, verify, skipped, results, left_out=""):
    wanted = as_set(tags)
    unwanted = as_set(left_out) - {""}
    every = [
        check for play in yaml.safe_load(Path(verify).read_text())
        for check in checks(play.get("tasks", []), as_set(play.get("tags", [])))
    ]
    selected = {name for name, own in every if "all" in wanted or own & (wanted | {"always"})}
    without = {name for name, own in every if name in selected and own & unwanted}
    selected -= without

    reasons = {}
    for line in Path(skipped).read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            name, *reason = line.split(maxsplit=1)
            if not reason:
                sys.exit(f"{skipped}: give a reason for skipping {name}")
            reasons[name] = reason[0]

    rows = [line.split("\t") for line in Path(results).read_text().splitlines()]
    ran = {row[2] for row in rows if row[2].startswith("check_") and row[0] != "skipped"}

    problems = [f"{name} is in {skipped}, but {verify} has no such check"
                for name in sorted(reasons.keys() - {name for name, _ in every})]
    problems += [f"{name} is in {skipped}, but it ran" for name in sorted(ran & reasons.keys())]
    problems += [f"{name} did not run, and {skipped} doesn't list it"
                 for name in sorted(selected - ran - reasons.keys())]
    problems += [f"{name} ran, but is not one of {verify}'s checks for {tags}"
                 for name in sorted(ran - selected - reasons.keys())]
    if not selected:
        problems.append(f"{verify} has no checks for {tags}")
    if unwanted and not without:
        problems.append(f"{verify} has no checks for {tags} to leave out with {left_out}")

    print(f"{len(ran)} checks ran, {len(selected & reasons.keys())} skipped on purpose:")
    for name in sorted(selected & reasons.keys()):
        print(f"  {name}: {reasons[name]}")
    if without:
        print(f"Left out by this test ({left_out}): {', '.join(sorted(without))}")
    print("\n".join(problems))
    return bool(problems)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
