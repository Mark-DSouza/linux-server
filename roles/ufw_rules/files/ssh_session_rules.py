"""Print, as JSON, which of the given ufw rules an open SSH session may need.

argv[1] is a JSON list of rules in `ufw show added` form, without the leading
"ufw" (for example "allow from 192.168.0.0/24 to any port 22 proto tcp
comment 'base: SSH from LAN'"). Rules that would admit any established
connection to the SSH port are returned, so the caller can keep them. When it
isn't clear whether a rule admits one, the rule is returned too: a rule is left
out only if some part of it certainly rules out every open session.
"""

import ipaddress
import json
import re
import subprocess
import sys

SSH_PORT = 22
# SSH clients connect from a port from here up, and a different one each time.
FIRST_CLIENT_PORT = 1024

# What `ufw show added` prints (UFWCommandRule.get_command in ufw's parser.py).
NAME = r"(?:'[^']+'|[^\s']+)"
END = r"(?: {word} (?P<{key}>\S+)(?: port (?P<{key}_port>\S+)| app (?P<{key}_app>{name}))?)?"
LONG = re.compile(
    r"(?P<action>\S+)(?: (?P<direction>in|out)(?: on (?P<iface>\S+))?)?(?: log(?:-all)?)?"
    + END.format(word="from", key="src", name=NAME)
    + END.format(word="to", key="dst", name=NAME)
    + r"(?: proto (?P<proto>\S+))?"
)
# "allow 22/tcp", "allow 22"
SHORT = re.compile(
    r"(?P<action>\S+)(?: (?P<direction>in|out))?(?: log(?:-all)?)?"
    r" (?P<dst_port>[\d,:]+)(?:/(?P<proto>\S+))?"
)
# "allow OpenSSH"
PROFILE = re.compile(
    r"(?P<action>\S+)(?: (?P<direction>in|out))?(?: log(?:-all)?)? (?P<dst_app>" + NAME + ")"
)
OTHER_PROTOCOLS = {"udp", "ipv6", "esp", "ah", "igmp", "gre", "vrrp"}


def run(*command):
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout


def split_address(endpoint):
    """The address, interface and port in a column of `ss`, such as [fe80::1]%eth0:22."""
    host, _, port = endpoint.rpartition(":")
    address, _, interface = host.replace("[", "").replace("]", "").partition("%")
    ip = ipaddress.ip_address(address)
    return getattr(ip, "ipv4_mapped", None) or ip, interface, int(port)


def interfaces(local, peer, addresses):
    """Every interface the session's packets may come in on, or None if that's unknown."""
    try:
        route = run("ip", "-o", "route", "get", str(peer), "from", str(local)).split()
        found = {route[route.index("dev") + 1]}
    except (subprocess.CalledProcessError, ValueError):
        return None
    # The way back needn't be the way in, for example with two interfaces on
    # one network, or a client that uses the address of another interface.
    return found | {name for name, own in addresses if local == own.ip or peer in own.network}


def sessions():
    addresses = [
        (fields[1], ipaddress.ip_interface(fields[3]))
        for fields in map(str.split, run("ip", "-o", "addr", "show").splitlines())
    ]
    found = []
    for line in run("ss", "-Htn", "state", "established", f"( sport = :{SSH_PORT} )").splitlines():
        (local, interface, _), (peer, _, peer_port) = map(split_address, line.split()[-2:])
        found.append({
            "local": local,
            "peer": peer,
            "peer_port": peer_port,
            # A link-local address says which interface it is on.
            "interfaces": {interface} if local.is_link_local and interface else interfaces(local, peer, addresses),
        })
    return found


# Each of these is True, False, or None for "can't tell".

def port_in(spec, wanted):
    """Whether a rule's ports (such as 80,8000:8100) include one of the wanted ports."""
    if spec in (None, "any"):
        return True
    if not re.fullmatch(r"\d+(:\d+)?(,\d+(:\d+)?)*", spec):
        return None
    ranges = [part.split(":") for part in spec.split(",")]
    return any(int(r[0]) <= wanted[-1] and wanted[0] <= int(r[-1]) for r in ranges)


def address_in(spec, address):
    if spec in (None, "any"):
        return True
    try:
        return address in ipaddress.ip_network(spec, strict=False)
    except ValueError:
        return None


def interface_in(spec, names):
    if spec is None:
        return True
    if names is None:
        return None
    # iptables reads a trailing + as "any name that starts like this".
    return any(name.startswith(spec[:-1]) if spec.endswith("+") else name == spec for name in names)


def protocol_is_tcp(spec):
    if spec in (None, "any", "tcp"):
        return True
    return False if spec in OTHER_PROTOCOLS else None


def may_admit(rule, session):
    """False only if the rule certainly doesn't let the session in."""
    rule = re.sub(r"\s+comment\s+'.*'$", "", rule.strip())
    # Forwarded traffic, or a rule that lets nothing in.
    if rule.split(" ")[0] in ("route", "deny", "reject"):
        return False
    match = LONG.fullmatch(rule) or SHORT.fullmatch(rule) or PROFILE.fullmatch(rule)
    if not match or match["action"] not in ("allow", "limit"):
        return True
    r = {"iface": None, "proto": None, "src": None, "src_port": None, "dst": None, "dst_port": None}
    r |= match.groupdict()
    if r["direction"] == "out":
        return False
    # An application profile (dst_app, src_app) stands for ports and protocols
    # that aren't in the rule: it never rules a session out.
    return False not in (
        interface_in(r["iface"], session["interfaces"]),
        address_in(r["src"], session["peer"]),
        address_in(r["dst"], session["local"]),
        port_in(r["src_port"], range(min(FIRST_CLIENT_PORT, session["peer_port"]), 65536)),
        port_in(r["dst_port"], [SSH_PORT]),
        protocol_is_tcp(r["proto"]),
    )


def main():
    rules = json.loads(sys.argv[1])
    open_sessions = sessions()
    keep = [rule for rule in rules if any(may_admit(rule, s) for s in open_sessions)]
    print(json.dumps(keep))


if __name__ == "__main__":
    main()
