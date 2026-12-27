# linux-server: `homeserver`

Ansible-managed Ubuntu Server home cloud on an old Lenovo laptop. See `docs/PLAN.md` for the agreed design.

## Agent skills

### Issue tracker

Issues are tracked in GitHub Issues on Mark-DSouza/linux-server, using the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

## Working rules

- Claude runs in WSL and manages the server over SSH; it doesn't run on the server (3 GB RAM).
- Never run `wsl --shutdown` or `wsl --terminate`: WSL is the user's main workspace and it would end the session.
- Ask before anything destructive or anything that could cut off SSH (sshd, ufw, netplan). Recovery means going to the laptop. Test sshd changes with `sshd -t` and keep one session open while testing a new login. Use `netplan try` for network changes.
- Nothing is exposed to the internet and no router ports are forwarded without an explicit decision from the user.
- Keep services light (about 2.5 GB RAM left for workloads).
- A new role comes with tests and a play in `verify.yml`. See "What a change needs" in `README.md`, and run `tests/check` before pushing.
