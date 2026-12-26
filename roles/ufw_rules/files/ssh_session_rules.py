"""Print, as JSON, which of the given ufw rules let an open SSH session in.

argv[1] is a JSON list of rules in `ufw show added` form, without the leading
"ufw" (for example "allow from 192.168.0.0/24 to any port 22 proto tcp
comment 'base: SSH from LAN'"). Rules that would admit any established
connection to the SSH port are returned, so the caller can keep them.
"""

import ipaddress
import json
import re
import subprocess
import sys

SSH_PORT = 22


def sessions():
    out = subprocess.run(
        ["ss", "-Htn", "state", "established", f"( sport = :{SSH_PORT} )"],
        capture_output=True, text=True, check=True,
    ).stdout
    addrs = subprocess.run(
        ["ip", "-o", "addr", "show"], capture_output=True, text=True, check=True
    ).stdout
    owner = {}
    for line in addrs.splitlines():
        f = line.split()
        owner[f[3].split("/")[0]] = f[1]
    found = []
    for line in out.splitlines():
        f = line.split()
        local, peer = f[-2], f[-1]
        lip = local.rsplit(":", 1)[0].strip("[]").split("%")[0]
        pip = peer.rsplit(":", 1)[0].strip("[]").split("%")[0]
        lip = lip.removeprefix("::ffff:")
        pip = pip.removeprefix("::ffff:")
        found.append({"local": lip, "peer": pip, "iface": owner.get(lip)})
    return found


def parse(rule):
    rule = re.sub(r"\s+comment\s+'.*'$", "", rule.strip())
    t = rule.split()
    r = {"route": False, "iface": None, "src": "any", "dst": "any",
         "port": None, "proto": None}
    if t and t[0] == "route":
        r["route"] = True
        t = t[1:]
    r["action"] = t[0] if t else None
    t = t[1:]
    i = 0
    while i < len(t):
        w = t[i]
        if w == "in" and t[i + 1:i + 2] == ["on"]:
            r["iface"] = t[i + 2]
            i += 3
        elif w == "out" and t[i + 1:i + 2] == ["on"]:
            i += 3
        elif w in ("from", "to", "port", "proto") and i + 1 < len(t):
            r[{"from": "src", "to": "dst"}.get(w, w)] = t[i + 1]
            i += 2
        elif w in ("in", "out"):
            i += 1
        else:
            # Simple form: "allow 22/tcp", "allow 22".
            port, _, proto = w.partition("/")
            r["port"], r["proto"] = port, proto or None
            i += 1
    return r


def port_matches(spec, port):
    if spec is None:
        return True
    for part in spec.split(","):
        lo, _, hi = part.partition(":")
        if lo.isdigit() and int(lo) <= port <= int(hi or lo):
            return True
    return False


def addr_in(spec, addr):
    if spec == "any":
        return True
    try:
        return ipaddress.ip_address(addr) in ipaddress.ip_network(spec, strict=False)
    except ValueError:
        return False


def admits(r, s):
    return (
        not r["route"]
        and r["action"] in ("allow", "limit")
        and r["proto"] in (None, "tcp")
        and port_matches(r["port"], SSH_PORT)
        and r["iface"] in (None, s["iface"])
        and addr_in(r["src"], s["peer"])
        and addr_in(r["dst"], s["local"])
    )


def main():
    rules = json.loads(sys.argv[1])
    open_sessions = sessions()
    keep = [rule for rule in rules if any(admits(parse(rule), s) for s in open_sessions)]
    print(json.dumps(keep))


if __name__ == "__main__":
    main()
