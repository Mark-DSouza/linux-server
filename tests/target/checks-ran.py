#!/usr/bin/env python3
"""checks-ran.py <tags> <verify.yml> <verify-checks> <results> [<left out tags>]

Fail unless a verify run with these tags ran exactly the checks it should: all
that verify.yml has for the tags, except those that verify-checks lists as
skipped. A check is a task that registers a check_<name> variable, as verify's
summary has it. Also fail unless verify.yml and verify-checks have the same
checks, whatever the tags, so that none can disappear unnoticed.
Checks with a left out tag must not run: the test didn't apply what they check.
"""

import re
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


def read_list(path):
    """Every listed check, with why it is skipped (None if it runs)."""
    listed = {}
    for line in Path(path).read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        entry = re.fullmatch(r"(check_\w+)(?: +skipped: +(\S.*))?", line)
        if not entry:
            sys.exit(f"{path}: this line is not '<check>' or '<check>  skipped: <why>': {line}")
        if entry[1] in listed:
            sys.exit(f"{path} has this check twice: {entry[1]}")
        listed[entry[1]] = entry[2]
    return listed


def main(tags, verify, list_file, results, left_out=""):
    wanted = as_set(tags)
    unwanted = as_set(left_out) - {""}
    every = [
        check for play in yaml.safe_load(Path(verify).read_text())
        for check in checks(play.get("tasks", []), as_set(play.get("tags", [])))
    ]
    selected = {name for name, own in every if "all" in wanted or own & (wanted | {"always"})}
    without = {name for name, own in every if name in selected and own & unwanted}
    selected -= without

    listed = read_list(list_file)
    reasons = {name: why for name, why in listed.items() if why}
    names = {name for name, _ in every}

    rows = [line.split("\t") for line in Path(results).read_text().splitlines()]
    ran = {row[2] for row in rows if row[2].startswith("check_") and row[0] != "skipped"}

    problems = [f"{name} is in {list_file}, but {verify} has no such check" for name in sorted(listed.keys() - names)]
    problems += [f"{name} is in {verify}, but not in {list_file}: add it there" for name in sorted(names - listed.keys())]
    problems += [f"{name} ran, but {list_file} lists it as skipped" for name in sorted(ran & reasons.keys())]
    problems += [f"{name} did not run, and {list_file} doesn't list it as skipped"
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
    print("\n".join(f"FAILED: {problem}" for problem in problems))
    return bool(problems)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
