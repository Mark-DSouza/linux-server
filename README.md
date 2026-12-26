# linux-server: `homeserver`

Turning an old Lenovo E41-15 laptop into a small self-hosted "AWS-like" home cloud running Ubuntu Server, managed over SSH from WSL with Ansible.

| AWS | homeserver |
|---|---|
| EC2 | Incus (system containers, VMs only when needed) |
| S3  | Garage |
| RDS | PostgreSQL + pgBackRest (backups to Garage) |

See [docs/PLAN.md](docs/PLAN.md) for the agreed design and order of work, and [docs/INSTALL.md](docs/INSTALL.md) for installing Ubuntu Server on the laptop.
