# Load test of 2026-12-29 18:37 UTC: combined, backup, wsl

- **The test finished**
- Version of the configuration: ae32356
- Written to the disk: 8.0 GB, and 33.4 of 100 GB by all load tests so far
- Everything that the test created is gone.

## Everything together: load on db and garage, while containers are launched and deleted

- **db: reads and writes, 4 clients:** the combined run does 41% of what the service alone does.
- **db: time for a read:** the combined run takes 1.7 times as long as the service alone.
- **db: time for a write:** the combined run takes 2.6 times as long as the service alone.
- **garage: uploads of small objects, 2 connections:** the combined run does 19% of what the service alone does.
- **garage: downloads of small objects, 2 connections:** the combined run does 54% of what the service alone does.
- **Incus: launching a container:** the combined run takes 5.5 times as long as the service alone.

|  | where | result | average / 95% within (ms) | CPU busy | disk busy | waiting for memory | memory available (MiB) | CPU (°C) | written (GB) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| db: reads and writes, 4 clients | service alone | 33.8 transactions/s | - | 6% | 99% | 0% | 2365 | 50.25 | 0.10 |
| db: reads and writes, 4 clients | combined run | 13.7 transactions/s | - | 14% | 100% | 0% | 2286 | 61.75 | 0.30 |
| db: time for a read | service alone | 42.98 ms | 42.98 / 86.61 | 6% | 99% | 0% | 2365 | 50.25 | 0.10 |
| db: time for a read | combined run | 74.2 ms | 74.2 / 185.33 | 14% | 100% | 0% | 2286 | 61.75 | 0.30 |
| db: time for a write | service alone | 364.21 ms | 364.21 / 576.73 | 6% | 99% | 0% | 2365 | 50.25 | 0.10 |
| db: time for a write | combined run | 947.85 ms | 947.85 / 1815.12 | 14% | 100% | 0% | 2286 | 61.75 | 0.30 |
| garage: uploads of small objects, 2 connections | service alone | 5.4 objects/s | 543.73 / 1841.57 | 16% | 99% | 0% | 2351 | 51 | 0.70 |
| garage: uploads of small objects, 2 connections | combined run | 1 objects/s | 2870.14 / 9462.97 | 14% | 100% | 0% | 2286 | 61.75 | 0.30 |
| garage: downloads of small objects, 2 connections | service alone | 25.8 objects/s | 90.4 / 249.99 | 16% | 99% | 0% | 2351 | 51 | 0.70 |
| garage: downloads of small objects, 2 connections | combined run | 14 objects/s | 167.3 / 330.63 | 14% | 100% | 0% | 2286 | 61.75 | 0.30 |
| Incus: launching a container | service alone | 10.9 s | - | 25% | 66% | 0% | 2309 | 67.75 | 0.45 |
| Incus: launching a container | combined run | 59.5 s | - | 14% | 100% | 0% | 2286 | 61.75 | 0.30 |

## A backup of db during the combined load

- **The backup finished** in 493 s, and copied 639 MB.
- **Without this load:** the backup of 2026-12-29 18:35 UTC, of the same type (diff), took 37 s and copied 639 MB. So this one took 456 s longer (13.3 times as long).

- **db: reads and writes, 4 clients:** the run during a backup does 81% of what the combined run does.
- **db: time for a read:** the run during a backup takes 1.3 times as long as the combined run.
- **db: time for a write:** the run during a backup takes 1.2 times as long as the combined run.
- **garage: uploads of small objects, 2 connections:** the run during a backup does 90% of what the combined run does.
- **garage: downloads of small objects, 2 connections:** the run during a backup does 100% of what the combined run does.
- **Incus: launching a container:** the run during a backup takes 1.0 times as long as the combined run.

|  | where | result | average / 95% within (ms) | CPU busy | disk busy | waiting for memory | memory available (MiB) | CPU (°C) | written (GB) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| db: reads and writes, 4 clients | combined run | 13.7 transactions/s | - | 14% | 100% | 0% | 2286 | 61.75 | 0.30 |
| db: reads and writes, 4 clients | run during a backup | 11.1 transactions/s | - | 15% | 99% | 0% | 2252 | 63.25 | 0.31 |
| db: time for a read | combined run | 74.2 ms | 74.2 / 185.33 | 14% | 100% | 0% | 2286 | 61.75 | 0.30 |
| db: time for a read | run during a backup | 93.92 ms | 93.92 / 243 | 15% | 99% | 0% | 2252 | 63.25 | 0.31 |
| db: time for a write | combined run | 947.85 ms | 947.85 / 1815.12 | 14% | 100% | 0% | 2286 | 61.75 | 0.30 |
| db: time for a write | run during a backup | 1148.19 ms | 1148.19 / 2425.54 | 15% | 99% | 0% | 2252 | 63.25 | 0.31 |
| garage: uploads of small objects, 2 connections | combined run | 1 objects/s | 2870.14 / 9462.97 | 14% | 100% | 0% | 2286 | 61.75 | 0.30 |
| garage: uploads of small objects, 2 connections | run during a backup | 0.9 objects/s | 3299.97 / 11129.1 | 15% | 99% | 0% | 2252 | 63.25 | 0.31 |
| garage: downloads of small objects, 2 connections | combined run | 14 objects/s | 167.3 / 330.63 | 14% | 100% | 0% | 2286 | 61.75 | 0.30 |
| garage: downloads of small objects, 2 connections | run during a backup | 14 objects/s | 223.76 / 685.88 | 15% | 99% | 0% | 2252 | 63.25 | 0.31 |
| Incus: launching a container | combined run | 59.5 s | - | 14% | 100% | 0% | 2286 | 61.75 | 0.30 |
| Incus: launching a container | run during a backup | 59.6 s | - | 15% | 99% | 0% | 2252 | 63.25 | 0.31 |

## From WSL: what a user gets over the network

- **WSL waits for an answer:** the read in db takes 1.8 times as long as the network alone.
- **WSL waits for an answer:** the write in db takes 12.1 times as long as the network alone.
- **From WSL to the server:** the upload to garage does 54% of what the network alone does.
- **From the server to WSL:** the download from garage does 72% of what the network alone does.

|  | where | result | average / 95% within (ms) | CPU busy | disk busy | waiting for memory | memory available (MiB) | CPU (°C) | written (GB) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| WSL waits for an answer | network alone | 10.7 ms | 10.7 / 12.2 | 25% | 5% | 0% | 2352 | 58.625 | 0.02 |
| WSL waits for an answer | read in db | 19.4 ms | 19.4 / 51.7 | 4% | 61% | 0% | 2345 | 61.5 | 0.02 |
| WSL waits for an answer | write in db | 129.4 ms | 129.4 / 148.3 | 4% | 61% | 0% | 2345 | 61.5 | 0.02 |
| From WSL to the server | network alone | 90.1 Mbit/s | - | 25% | 5% | 0% | 2352 | 58.625 | 0.02 |
| From WSL to the server | upload to garage | 48.7 Mbit/s | - | 16% | 25% | 0% | 2356 | 58.5 | 0.10 |
| From the server to WSL | network alone | 73.8 Mbit/s | - | 25% | 5% | 0% | 2352 | 58.625 | 0.02 |
| From the server to WSL | download from garage | 53.5 Mbit/s | - | 17% | 8% | 0% | 2333 | 60 | 0.01 |
