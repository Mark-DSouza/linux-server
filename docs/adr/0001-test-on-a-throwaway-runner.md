# CI tests on a throwaway runner that acts as the server, and only advises

On every push, CI applies the real playbooks to a GitHub runner that stands in for `homeserver`, with throwaway secrets, and checks the result with `verify.yml`. This replaces the decision in #1 not to test in throwaway VMs: that was because the laptop can't spare the RAM, and GitHub's runners can.

- **The runner is the server.** Ansible connects to it over SSH as `root`, as it does to the laptop, and it is the control node too, in place of WSL. It has the server's Ubuntu release, systemd, ufw and kernel features, so the roles run unchanged. A VM or container inside the runner would add another layer below Incus and need more of its small disk. The price: these tests reconfigure the machine they run on, so they refuse to run anywhere but in CI.
- **A red check doesn't block merging.** GitHub has no branch protection for a private repo on the Free plan. Paying for Pro, making the repo public and a local pre-push hook were all rejected: there is one owner, who looks at `ci-ok` before merging.
- **Joining the tailnet is faked.** A real join needs an auth key in CI and would put throwaway machines on the tailnet the live server is on. Headscale would be one more service to run, and still not the real one. So `tailscale up` is replaced by a fake that records how it was called. The package, its repository, the service, the advertised route and the firewall rules are real.

## Consequences

Green doesn't prove laptop hardware, reboots or a real Tailscale join. After applying a change, run `verify.yml` against the laptop as well.
