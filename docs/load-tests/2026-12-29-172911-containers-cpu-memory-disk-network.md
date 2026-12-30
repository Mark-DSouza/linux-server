# Load test of 2026-12-29 17:29 UTC: containers, cpu, memory, disk, network

- **The test finished**
- Version of the configuration: ae32356
- Written to the disk: 6.5 GB, and 6.5 of 100 GB by all load tests so far
- Everything that the test created is gone.

## Containers that do nothing

- **Containers that fit:** 30, with a memory cap of 256 MiB each, next to db (512MiB), garage (256MiB)
- **No more, because** the test launches no more than 30.
- **Memory:** each one takes 21 MiB of the server's while it does nothing.
- **Time to launch:** 9.19 to 12.36 s, until all of its services have started.

| container | launched after (s) | ready after (s) | its own memory (MiB) | memory available (MiB) | CPU busy | disk busy | waiting for memory | CPU (°C) | written (GB) |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 2.02 | 9.85 | 25 | 2531 | 24% | 56% | 0% | 60.75 | 0.03 |
| 2 | 1.91 | 9.49 | 24 | 2498 | 26% | 67% | 0% | 62.5 | 0.03 |
| 3 | 1.96 | 9.74 | 26 | 2471 | 26% | 71% | 0% | 58.375 | 0.03 |
| 4 | 1.91 | 9.19 | 26 | 2424 | 26% | 64% | 0% | 63.125 | 0.03 |
| 5 | 1.91 | 9.19 | 26 | 2358 | 27% | 65% | 0% | 66.125 | 0.03 |
| 6 | 1.91 | 9.45 | 26 | 2370 | 26% | 65% | 0% | 64.375 | 0.03 |
| 7 | 1.81 | 9.6 | 27 | 2338 | 26% | 66% | 0% | 64 | 0.04 |
| 8 | 1.76 | 9.79 | 27 | 2317 | 22% | 57% | 0% | 64.625 | 0.03 |
| 9 | 2.01 | 10.15 | 24 | 2280 | 23% | 63% | 0% | 62.375 | 0.04 |
| 10 | 2.11 | 10.65 | 24 | 2216 | 25% | 72% | 0% | 62.75 | 0.04 |
| 11 | 1.86 | 9.5 | 26 | 2208 | 27% | 67% | 0% | 64.5 | 0.04 |
| 12 | 1.86 | 10.45 | 26 | 2171 | 22% | 62% | 0% | 64.5 | 0.04 |
| 13 | 1.81 | 10.39 | 26 | 2140 | 24% | 62% | 0% | 63 | 0.04 |
| 14 | 2.06 | 10.55 | 25 | 2103 | 24% | 66% | 0% | 62 | 0.04 |
| 15 | 2.06 | 11.15 | 26 | 2058 | 25% | 73% | 0% | 66.5 | 0.04 |
| 16 | 1.86 | 10.45 | 26 | 2029 | 23% | 63% | 0% | 57.5 | 0.04 |
| 17 | 2.06 | 10.5 | 26 | 2007 | 25% | 66% | 1% | 64.125 | 0.03 |
| 18 | 2.47 | 11.66 | 27 | 1982 | 22% | 65% | 0% | 60 | 0.04 |
| 19 | 2.31 | 11.55 | 27 | 1941 | 25% | 72% | 0% | 61.125 | 0.04 |
| 20 | 1.96 | 12.36 | 25 | 1893 | 23% | 76% | 0% | 62.75 | 0.04 |
| 21 | 2.41 | 11.41 | 27 | 1909 | 26% | 74% | 1% | 62.125 | 0.04 |
| 22 | 1.96 | 10.85 | 26 | 1919 | 26% | 74% | 2% | 62.25 | 0.04 |
| 23 | 2.06 | 10.39 | 25 | 1929 | 26% | 70% | 1% | 65.625 | 0.04 |
| 24 | 2.01 | 10.5 | 24 | 1936 | 27% | 69% | 2% | 64.125 | 0.04 |
| 25 | 2.16 | 11.75 | 27 | 1939 | 25% | 77% | 2% | 64.75 | 0.04 |
| 26 | 2.06 | 10.2 | 25 | 1944 | 25% | 66% | 1% | 64 | 0.03 |
| 27 | 2.11 | 10.1 | 25 | 1935 | 26% | 67% | 1% | 63.25 | 0.04 |
| 28 | 2.01 | 10.81 | 27 | 1940 | 26% | 72% | 2% | 63.5 | 0.04 |
| 29 | 1.96 | 10.1 | 25 | 1925 | 26% | 69% | 1% | 63.75 | 0.04 |
| 30 | 2.16 | 11.66 | 25 | 1903 | 24% | 76% | 2% | 63.75 | 0.03 |

## CPU of the host: looking for prime numbers

|  | where | result | average / 95% within (ms) | CPU busy | disk busy | waiting for memory | memory available (MiB) | CPU (°C) | written (GB) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 thread | - | 435.43 events/s | - | 28% | 10% | 0% | 2553 | 65 | 0.02 |
| 4 threads | - | 1507 events/s | - | 98% | 3% | 0% | 2575 | 73.5 | 0.00 |

## Memory of the host

|  | where | result | average / 95% within (ms) | CPU busy | disk busy | waiting for memory | memory available (MiB) | CPU (°C) | written (GB) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Reading, 1 thread | - | 5231 MiB/s | - | 28% | 4% | 0% | 2525 | 65.875 | 0.00 |
| Reading, 4 threads | - | 11256 MiB/s | - | 97% | 4% | 0% | 2550 | 67.25 | 0.00 |
| Writing, 1 thread | - | 3200 MiB/s | - | 32% | 3% | 0% | 2538 | 73.375 | 0.00 |
| Writing, 4 threads | - | 4797 MiB/s | - | 96% | 3% | 0% | 2560 | 72.375 | 0.00 |

## Disk of the host, and the Incus pool on it: a file of 2048 MiB, large (1 MiB) and small (4 KiB) requests, one at a time

- **Large sequential writes:** the pool does 82% of what the host does.
- **Large sequential reads:** the pool does 77% of what the host does.
- **Small random reads:** the pool does 94% of what the host does.
- **Small random writes:** the pool does 9% of what the host does.

|  | where | result | average / 95% within (ms) | CPU busy | disk busy | waiting for memory | memory available (MiB) | CPU (°C) | written (GB) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Large sequential writes | host | 111.7 MB/s | 9.22 / 8.98 | 5% | 92% | 0% | 2583 | 62.25 | 2.08 |
| Large sequential writes | pool | 91.4 MB/s | 11.29 / 25.3 | 13% | 66% | 0% | 2585 | 61 | 2.15 |
| Large sequential reads | host | 117.8 MB/s | 8.88 / 8.98 | 6% | 93% | 0% | 2562 | 63.75 | 0.14 |
| Large sequential reads | pool | 90.6 MB/s | 11.55 / 22.68 | 6% | 88% | 0% | 2583 | 51.375 | 0.00 |
| Small random reads | host | 106.1 reads/s | 9.4 / 14.88 | 4% | 96% | 0% | 2561 | 58.75 | 0.00 |
| Small random reads | pool | 100 reads/s | 9.97 / 15.4 | 4% | 94% | 0% | 2578 | 50.75 | 0.00 |
| Small random writes | host | 94.1 writes/s | 10.6 / 16.06 | 5% | 96% | 0% | 2555 | 60 | 0.01 |
| Small random writes | pool | 8.8 writes/s | 113 / 122.16 | 4% | 96% | 0% | 2581 | 57.375 | 0.04 |

## Network between the server and WSL, over SSH

|  | where | result | average / 95% within (ms) | CPU busy | disk busy | waiting for memory | memory available (MiB) | CPU (°C) | written (GB) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Delay, there and back | - | 9 ms | 9 / 10.9 | 24% | 3% | 0% | 2552 | 58 | 0.01 |
| From WSL to the server | - | 77.1 Mbit/s | - | 24% | 3% | 0% | 2552 | 58 | 0.01 |
| From the server to WSL | - | 71.4 Mbit/s | - | 24% | 3% | 0% | 2552 | 58 | 0.01 |
