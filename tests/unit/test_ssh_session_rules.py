"""Which stale ufw rules does ssh_session_rules.py keep, because they let an open SSH session in, or may?

The script runs as a command. Fake `ss` and `ip` commands supply the system
state, in the format of the real ones. Rules are in the form `ufw show added`
prints.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "roles/ufw_rules/files/ssh_session_rules.py"

ADDRESSES = r"""
1: lo    inet 127.0.0.1/8 scope host lo\       valid_lft forever preferred_lft forever
1: lo    inet6 ::1/128 scope host noprefixroute \       valid_lft forever preferred_lft forever
3: wlp2s0    inet 192.168.0.62/24 metric 600 brd 192.168.0.255 scope global dynamic wlp2s0\       valid_lft 84000sec preferred_lft 84000sec
3: wlp2s0    inet6 2001:db8::62/64 scope global dynamic mngtmpaddr noprefixroute \       valid_lft 7000sec preferred_lft 3000sec
3: wlp2s0    inet6 fe80::62/64 scope link \       valid_lft forever preferred_lft forever
4: tailscale0    inet 100.64.0.5/32 scope global tailscale0\       valid_lft forever preferred_lft forever
4: tailscale0    inet6 fd7a:115c:a1e0::5/128 scope global \       valid_lft forever preferred_lft forever
6: enp1s0    inet 192.168.0.63/24 metric 100 brd 192.168.0.255 scope global dynamic enp1s0\       valid_lft 84000sec preferred_lft 84000sec
5: incusbr0    inet 10.77.0.1/24 scope global incusbr0\       valid_lft forever preferred_lft forever
""".strip()

# Open SSH sessions: the local and peer columns of `ss`.
LAN = "192.168.0.62:22 192.168.0.100:51234"
LAN_MAPPED = "[::ffff:192.168.0.62]:22 [::ffff:192.168.0.100]:51234"
LAN_V6 = "[2001:db8::62]:22 [2001:db8::100]:51234"
LAN_LINK_LOCAL = "[fe80::62]%wlp2s0:22 [fe80::100]:51234"
TAILNET = "100.64.0.5:22 100.64.0.9:51234"
TAILNET_V6 = "[fd7a:115c:a1e0::5]:22 [fd7a:115c:a1e0::9]:51234"
# To the server's incusbr0 address, through the advertised subnet route.
TAILNET_TO_BRIDGE = "10.77.0.1:22 100.64.0.9:51234"
# From a network the server has no route to.
UNROUTED = "192.168.0.62:22 203.0.113.9:51234"

# The interface behind which `ip` finds each client.
ROUTES = {
    "192.168.0.100": "wlp2s0",
    "2001:db8::100": "wlp2s0",
    "100.64.0.9": "tailscale0",
    "fd7a:115c:a1e0::9": "tailscale0",
}

# The fakes answer only the calls whose output format is copied above.
FAKE_SS = """#!/bin/sh
[ "$*" = "-Htn state established ( sport = :22 )" ] || { echo "fake ss: unexpected $*" >&2; exit 2; }
cat "$FAKE_STATE/sessions"
"""
FAKE_IP = """#!/bin/sh
case "$*" in
  "-o addr show") cat "$FAKE_STATE/addresses" ;;
  "-o route get "*" from "*)
    [ -e "$FAKE_STATE/route-$4" ] || { echo "RTNETLINK answers: Network is unreachable" >&2; exit 2; }
    echo "$4 from $6 dev $(cat "$FAKE_STATE/route-$4") uid 0 \\    cache " ;;
  *) echo "fake ip: unexpected $*" >&2; exit 2 ;;
esac
"""


@pytest.fixture
def kept(tmp_path):
    """kept(rules, sessions): the rules the script says to keep."""
    for name, text in {"ss": FAKE_SS, "ip": FAKE_IP}.items():
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(0o755)
    (tmp_path / "addresses").write_text(ADDRESSES + "\n")
    for client, interface in ROUTES.items():
        (tmp_path / f"route-{client}").write_text(interface)

    def kept(rules, sessions):
        (tmp_path / "sessions").write_text("".join(f"0      0      {s} \n" for s in sessions))
        result = subprocess.run(
            [sys.executable, SCRIPT, json.dumps(rules)],
            env=os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}", "FAKE_STATE": str(tmp_path)},
            capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    return kept


@pytest.mark.parametrize(("session", "rule"), [
    # Source and destination addresses
    (LAN, "allow from 192.168.0.0/24 to any port 22 proto tcp"),
    (LAN, "allow from 192.168.0.0/255.255.255.0 to any port 22 proto tcp"),
    (LAN, "allow from 192.168.0.100 to any port 22 proto tcp"),
    (LAN, "allow from 192.168.0.100 to 192.168.0.62 port 22 proto tcp"),
    (LAN, "allow to 192.168.0.62 port 22 proto tcp"),
    (LAN, "allow from 192.168.0.0/24"),
    (LAN, "allow to any"),
    # Protocols
    (LAN, "allow 22/tcp"),
    (LAN, "allow 22"),
    (LAN, "allow to any proto tcp"),
    # Port lists and ranges
    (LAN, "allow 22,2222/tcp"),
    (LAN, "allow 80,443,22/tcp"),
    (LAN, "allow 20:30/tcp"),
    (LAN, "allow 22:30/tcp"),
    (LAN, "allow 10:22/tcp"),
    (LAN, "allow 80,20:30/tcp"),
    (LAN, "allow from 192.168.0.0/24 to any port 20:30,2222 proto tcp"),
    # A source port next to the destination port
    (LAN, "allow from 192.168.0.0/24 port 1024:65535 to any port 22 proto tcp"),
    # Interfaces
    (LAN, "allow in on wlp2s0"),
    (LAN, "allow in on wlp2s0 to any port 22 proto tcp"),
    (LAN, "allow in on wlp2s0 from 192.168.0.0/24 to any port 22 proto tcp"),
    (TAILNET, "allow in on tailscale0 to any port 22 proto tcp"),
    # limit lets connections in too
    (LAN, "limit 22/tcp"),
    (LAN, "limit in on wlp2s0 to any port 22 proto tcp"),
    # Logging, on a rule that names the port
    (LAN, "allow log 22/tcp"),
    (LAN, "allow in on wlp2s0 log-all to any port 22 proto tcp"),
    # IPv6
    (LAN_V6, "allow from 2001:db8::/64 to any port 22 proto tcp"),
    (LAN_V6, "allow from 2001:db8::100 to 2001:db8::62 port 22 proto tcp"),
    (LAN_V6, "allow in on wlp2s0 to any port 22 proto tcp"),
    (LAN_V6, "allow 22/tcp"),
    (TAILNET_V6, "allow in on tailscale0 to any port 22 proto tcp"),
    # IPv4-mapped: an IPv4 session on sshd's IPv6 socket
    (LAN_MAPPED, "allow from 192.168.0.0/24 to any port 22 proto tcp"),
    (LAN_MAPPED, "allow from 192.168.0.100 to 192.168.0.62 port 22 proto tcp"),
    (LAN_MAPPED, "allow in on wlp2s0 to any port 22 proto tcp"),
])
def test_rule_that_lets_the_session_in_is_kept(kept, session, rule):
    rule += " comment 'base: SSH'"
    assert kept([rule], [session]) == [rule]


@pytest.mark.parametrize(("session", "rule"), [
    # Source and destination addresses
    (LAN, "allow from 192.168.1.0/24 to any port 22 proto tcp"),
    (LAN, "allow from 192.168.0.101 to any port 22 proto tcp"),
    (LAN, "allow to 10.77.0.1 port 22 proto tcp"),
    # Protocols
    (LAN, "allow 22/udp"),
    (LAN, "allow from 192.168.0.0/24 to any port 22 proto udp"),
    (LAN, "allow from 192.168.0.0/24 proto esp"),
    # Port lists and ranges
    (LAN, "allow 2222/tcp"),
    (LAN, "allow 220"),
    (LAN, "allow 80,443/tcp"),
    (LAN, "allow 23:30/tcp"),
    (LAN, "allow 1:21/tcp"),
    # Interfaces
    (LAN, "allow in on tailscale0 to any port 22 proto tcp"),
    (LAN, "allow in on wlp2s0 from 10.0.0.0/8 to any port 22 proto tcp"),
    (TAILNET, "allow in on wlp2s0 to any port 22 proto tcp"),
    (TAILNET, "allow from 192.168.0.0/24 to any port 22 proto tcp"),
    # deny and reject let nothing in
    (LAN, "deny 22/tcp"),
    (LAN, "deny from 192.168.0.0/24 to any port 22 proto tcp"),
    (LAN, "reject 22/tcp"),
    # Routed rules are about forwarded traffic, not the server's own sshd
    (LAN, "route allow in on wlp2s0"),
    (LAN, "route allow 22/tcp"),
    (LAN, "route allow in on wlp2s0 out on incusbr0 to any port 22 proto tcp"),
    # The other IP version
    (LAN, "allow from 2001:db8::/64 to any port 22 proto tcp"),
    (LAN_V6, "allow from 192.168.0.0/24 to any port 22 proto tcp"),
    (LAN_V6, "allow from 2001:db8:1::/64 to any port 22 proto tcp"),
    (TAILNET_V6, "allow in on wlp2s0 to any port 22 proto tcp"),
    (LAN_MAPPED, "allow from 192.168.1.0/24 to any port 22 proto tcp"),
])
def test_rule_that_does_not_let_the_session_in_is_not_kept(kept, session, rule):
    assert kept([rule + " comment 'base: SSH'"], [session]) == []


@pytest.mark.parametrize("comment", [
    "base: SSH from LAN",
    "base: not port 8080 proto udp from 10.0.0.0/8",
    "base: Mark's laptop",
    "base: the comment 'quoted' here",
])
def test_comment_does_not_affect_the_result(kept, comment):
    ssh = f"allow from 192.168.0.0/24 to any port 22 proto tcp comment '{comment}'"
    web = f"allow from 192.168.0.0/24 to any port 80 proto tcp comment '{comment}'"
    assert kept([ssh, web], [LAN]) == [ssh]


def test_comment_that_looks_like_an_ssh_rule_does_not_keep_the_rule(kept):
    assert kept(["allow 80/tcp comment 'base: allow from any to any port 22'"], [LAN]) == []


def test_a_rule_is_kept_if_it_lets_any_of_several_sessions_in(kept):
    lan = "allow from 192.168.0.0/24 to any port 22 proto tcp comment 'base: SSH from LAN'"
    other = "allow from 10.0.0.0/8 to any port 22 proto tcp comment 'base: SSH from LAN'"
    tailnet = "allow in on tailscale0 to any port 22 proto tcp comment 'tailscale: SSH'"
    everyone = "allow 22/tcp comment 'base: SSH'"
    assert kept([tailnet, other, lan, everyone], [LAN, TAILNET_V6]) == [tailnet, lan, everyone]


def test_without_sessions_nothing_is_kept(kept):
    assert kept(["allow 22/tcp comment 'base: SSH'", "allow to any comment 'base: all'"], []) == []


def test_without_rules_nothing_is_kept(kept):
    assert kept([], [LAN]) == []


# --- When in doubt, keep the rule ---

@pytest.mark.parametrize(("session", "rule"), [
    # An application profile: its ports aren't in the rule.
    pytest.param(LAN, "allow OpenSSH", id="profile"),
    pytest.param(LAN, "limit OpenSSH", id="profile-limit"),
    pytest.param(LAN, "allow 'Remote Access'", id="profile-with-a-space"),
    pytest.param(LAN, "allow from 192.168.0.0/24 to any app OpenSSH", id="profile-from"),
    pytest.param(LAN, "allow in on wlp2s0 to any app 'Remote Access'", id="profile-with-a-space-interface"),
    pytest.param(TAILNET, "allow in on tailscale0 to any app OpenSSH", id="profile-interface"),
    # Logging without a port
    pytest.param(LAN, "allow log from 192.168.0.0/24", id="log-without-port"),
    pytest.param(LAN, "allow in on wlp2s0 log", id="log-interface"),
    # A source port: the client's next login comes from another port.
    pytest.param(LAN, "allow from 192.168.0.0/24 port 1024:65535 proto tcp", id="source-port-only"),
    pytest.param(LAN, "allow from any port 60000:65535 to any port 22 proto tcp", id="source-port-of-a-later-login"),
    pytest.param("192.168.0.62:22 192.168.0.100:1000", "allow from any port 1000 to any port 22 proto tcp",
                 id="source-port-low-but-in-use"),
    # iptables reads a trailing + as a wildcard.
    pytest.param(LAN, "allow in on wlp+ to any port 22 proto tcp", id="interface-wildcard"),
    # `ss` prints link-local as [addr]%interface:port.
    pytest.param(LAN_LINK_LOCAL, "allow in on wlp2s0 to any port 22 proto tcp", id="link-local-interface"),
    pytest.param(LAN_LINK_LOCAL, "allow to fe80::62 port 22 proto tcp", id="link-local-destination"),
    # The address in use belongs to one interface, but the client is behind another.
    pytest.param(TAILNET_TO_BRIDGE, "allow in on tailscale0 to any port 22 proto tcp", id="tailnet-to-bridge-address"),
    # Two interfaces on the home network: either may receive the client's packets.
    pytest.param(LAN, "allow in on enp1s0 to any port 22 proto tcp", id="second-interface-on-the-same-network"),
    # No route back to the client, so nothing says which interface it is behind.
    pytest.param(UNROUTED, "allow in on tailscale0 to any port 22 proto tcp", id="no-route"),
    # Not in a form the script knows
    pytest.param(LAN, "allow in on wlp2s0 to any port 80 proto tcp from-the-future yes", id="unknown-word"),
    pytest.param(LAN, "permit 80/tcp", id="unknown-action"),
    pytest.param(LAN, "allow from 192.168.1.0/99 to any port 22 proto tcp", id="unreadable-address"),
    pytest.param(LAN, "allow to any port 80-90 proto tcp", id="unreadable-port"),
    pytest.param(LAN, "allow to any port 22 proto new", id="unknown-protocol"),
])
def test_rule_that_may_let_the_session_in_is_kept(kept, session, rule):
    rule += " comment 'base: SSH'"
    assert kept([rule], [session]) == [rule]


@pytest.mark.parametrize(("session", "rule"), [
    # Part of the rule is unknown, but another part rules the session out.
    pytest.param(LAN, "allow from 10.0.0.0/8 to any app OpenSSH", id="profile-other-network"),
    pytest.param(LAN, "allow in on tailscale0 to any app OpenSSH", id="profile-other-interface"),
    pytest.param(LAN, "deny OpenSSH", id="profile-deny"),
    # Logging
    pytest.param(LAN, "allow log 80/tcp", id="log-other-port"),
    pytest.param(LAN, "allow in on tailscale0 log", id="log-other-interface"),
    # A source port no SSH client uses
    pytest.param(LAN, "allow from any port 22 proto tcp", id="source-port-22"),
    pytest.param(LAN, "allow from 192.168.0.0/24 port 67:68 to any port 22 proto tcp", id="source-port-low"),
    # Outgoing traffic
    pytest.param(LAN, "allow out 22/tcp", id="outgoing"),
    pytest.param(LAN, "allow out on wlp2s0 to any port 22 proto tcp", id="outgoing-interface"),
    # Wildcards for other interfaces
    pytest.param(LAN, "allow in on tailscale+ to any port 22 proto tcp", id="wildcard-other-interface"),
    # The interface of a link-local or subnet-routed session is known well enough to exclude others.
    pytest.param(LAN_LINK_LOCAL, "allow in on tailscale0 to any port 22 proto tcp", id="link-local-other-interface"),
    pytest.param(TAILNET_TO_BRIDGE, "allow in on wlp2s0 to any port 22 proto tcp", id="tailnet-to-bridge-other"),
])
def test_rule_that_clearly_does_not_let_the_session_in_is_not_kept(kept, session, rule):
    assert kept([rule + " comment 'base: SSH'"], [session]) == []


def test_ports_that_are_no_longer_declared_close(kept):
    stale = [
        "allow from 192.168.0.0/24 to any port 8443 proto tcp comment 'incus: API from LAN'",
        "allow in on tailscale0 to any port 8443 proto tcp comment 'tailscale: 8443'",
        "allow 8081/tcp comment 'base: no longer declared'",
        "allow 8000:8100/tcp comment 'base: no longer declared'",
        "route allow in on tailscale0 out on incusbr0 comment 'tailscale: to instances'",
    ]
    assert kept(stale, [LAN, LAN_V6, LAN_MAPPED, LAN_LINK_LOCAL, TAILNET, TAILNET_V6, TAILNET_TO_BRIDGE, UNROUTED]) == []
