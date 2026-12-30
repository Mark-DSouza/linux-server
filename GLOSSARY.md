# homeserver

A home cloud on an old laptop that would otherwise be e-waste. The aim is to get the most out of the hardware that is there.

## Load testing

**Saturation point**:
The load beyond which `homeserver` or one of its services does no more work, only slower work. Nothing has failed yet.
_Avoid_: Limit, maximum, capacity

**Breaking point**:
The load at which something fails: errors, a killed process, a hang, or lost access.
_Avoid_: Limit, crash point

**Overload**:
A fixed load past the saturation point, put on `homeserver` on purpose to see whether the guardrails hold. It ends with a verdict: pass, fail or undecided.
_Avoid_: Attack, stress test

**Guardrail**:
A setting that keeps a known breaking point from being reached in production, or keeps the failure from spreading.
_Avoid_: Limit, safeguard, protection

**Host reserve**:
The share of memory, CPU and disk time that containers can't take, kept for the kernel, SSH, Tailscale and Incus.
_Avoid_: Headroom, overhead, buffer

**Container total**:
The memory that all containers together may have, which is what the host reserve leaves. Their memory caps have to fit in it.
_Avoid_: Limit, quota, memory budget

## Monitoring

**Health line**:
What every login shows about `homeserver`: that all is OK, or a short list of what is wrong. Something that is over stays in it until the owner acknowledges it.
_Avoid_: Status message, health check, warning

**Heartbeat**:
A regular sign of life that `homeserver` sends to something outside it. Its absence is the only evidence that the whole server is down or cut off.
_Avoid_: Ping, health check, uptime check

**Alert**:
A message that reaches the owner without them looking, because something needs their attention.
_Avoid_: Alarm, notification, warning
