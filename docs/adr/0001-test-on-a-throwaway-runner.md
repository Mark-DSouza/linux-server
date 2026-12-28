# CI tests on a throwaway runner that acts as the server

On every push, CI applies the real playbooks to a GitHub runner that stands in for `homeserver`, with throwaway secrets, and checks the result with `verify.yml`. This replaces the decision in #1 not to test in throwaway VMs: that was because the laptop can't spare the RAM, and GitHub's runners can.

- **The runner is the server.** Ansible connects to it over SSH as `root`, as it does to the laptop, and it is the control node too, in place of WSL. It has the server's Ubuntu release, systemd, ufw and kernel features, so the roles run unchanged. A VM or container inside the runner would add another layer below Incus and need more of its small disk. The price: these tests reconfigure the machine they run on, so they refuse to run anywhere but in CI.
- **A red check blocks merging.** `main` is protected and only takes commits whose `ci-ok` is green, for the owner too.
- **Joining the tailnet is faked.** A real join needs an auth key in CI and would put throwaway machines on the tailnet the live server is on. Headscale would be one more service to run, and still not the real one. So `tailscale up` is replaced by a fake that records how it was called. The package, its repository, the service, the advertised route and the firewall rules are real.

## Consequences

Green doesn't prove laptop hardware, reboots or a real Tailscale join. After applying a change, run `verify.yml` against the laptop as well.

## Update, 2026-12-28: the repo is public

This first rejected making the repo public, so there was no branch protection and a red check only advised. It was reversed because a run costs about 70 of the 2,000 minutes a month that a private repo gets, and the test suite used nearly all of them in two days. Standard runners are free for public repos.

- **What this publishes:** `vault.yml` in its encrypted form, for good. The Vault password is long and random, so that is acceptable. If it ever leaks, change every secret in the file as well as the password, because old versions stay readable with the old one.
- **Rejected:** a new public repo with a clean history. No commit, issue or CI log held a secret, so it would only have lost the history and the issues.
- **CI still gets no real secrets.** GitHub blocks pushes that hold a secret it recognises, and runs from outside contributors' pull requests need the owner's approval.
