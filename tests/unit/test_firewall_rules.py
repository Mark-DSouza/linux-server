"""The ufw rules the roles declare, as final rules, with the real settings."""

import pytest


def test_declared_rules(renderer):
    """Every rule of every role: a new or changed rule has to be added here."""
    assert renderer.ufw_rules() == {
        "base": [
            "allow from 192.168.0.0/24 to any port 22 proto tcp comment 'base: SSH from LAN'",
        ],
        "tailscale": [
            "allow in on tailscale0 to any port 22 proto tcp comment 'tailscale: SSH'",
            "allow in on tailscale0 to any port 8443 proto tcp comment 'tailscale: Incus API/UI'",
            "route allow in on tailscale0 out on incusbr0 comment 'tailscale: to Incus instances'",
        ],
        "incus": [
            "allow from 192.168.0.0/24 to any port 8443 proto tcp comment 'incus: API/UI from LAN'",
            "allow in on incusbr0 to any port 67 proto udp comment 'incus: DHCP on incusbr0'",
            "allow in on incusbr0 to any port 53 proto udp comment 'incus: DNS on incusbr0'",
            "allow in on incusbr0 to any port 53 proto tcp comment 'incus: DNS on incusbr0'",
            "route allow in on incusbr0 comment 'incus: instances egress'",
        ],
    }


@pytest.mark.parametrize(("ports", "rules"), [
    pytest.param(["22"], [
        "allow in on tailscale0 to any port 22 proto tcp comment 'tailscale: SSH'",
    ], id="dropped"),
    pytest.param(["22", "8443", "3900"], [
        "allow in on tailscale0 to any port 22 proto tcp comment 'tailscale: SSH'",
        "allow in on tailscale0 to any port 8443 proto tcp comment 'tailscale: Incus API/UI'",
        "allow in on tailscale0 to any port 3900 proto tcp comment 'tailscale: Port 3900'",
    ], id="added"),
    pytest.param([22, 3900], [
        "allow in on tailscale0 to any port 22 proto tcp comment 'tailscale: SSH'",
        "allow in on tailscale0 to any port 3900 proto tcp comment 'tailscale: Port 3900'",
    ], id="unquoted"),
    pytest.param([], [], id="none"),
])
def test_tailscale_ports_give_one_rule_each(renderer, ports, rules):
    """Changing the list changes only those rules, not the route to the instances."""
    before = renderer.ufw_rules()
    route = "route allow in on tailscale0 out on incusbr0 comment 'tailscale: to Incus instances'"
    assert renderer.ufw_rules(tailscale_ufw_ports=ports) == before | {"tailscale": [*rules, route]}


def test_a_new_home_network_moves_the_lan_rules(renderer):
    rules = renderer.ufw_rules(lan_subnet="10.1.2.0/24")
    assert rules["base"] == ["allow from 10.1.2.0/24 to any port 22 proto tcp comment 'base: SSH from LAN'"]
    assert rules["incus"][0] == "allow from 10.1.2.0/24 to any port 8443 proto tcp comment 'incus: API/UI from LAN'"


@pytest.mark.parametrize("settings", [
    pytest.param({}, id="the real settings"),
    pytest.param({"lan_subnet": "10.1.2.0/24", "tailscale_interface": "ts9"}, id="other networks"),
    pytest.param({"tailscale_ufw_ports": [22, "3900"], "incus_https_port": 9443}, id="other ports"),
    pytest.param({"tailscale_ufw_ports": []}, id="no Tailscale ports"),
])
def test_verify_expects_the_rules_that_the_roles_declare(renderer, settings):
    """verify.yml has a list of its own (declared_ufw_rules): change it together with a role's."""
    declared = [rule for rules in renderer.ufw_rules(**settings).values() for rule in rules]
    assert sorted(renderer.ufw_rules_in_verify(**settings)) == sorted(declared)
