# Hardware and performance tests

[Home](../README.en.md) · [简体中文](hardware.md)

A Pi 4B you already own is a good starting point. Consider a Pi 5 for several active devices or extra services. For both boards, use Ethernet to the main router and 64-bit Raspberry Pi OS Lite. All models use [the same installer](../README.en.md#installation).

| Board | Suggested use | Considerations |
| --- | --- | --- |
| **Pi 4B** | Everyday gateway over Gigabit Ethernet | The 1 GB model automatically probes fewer nodes at once. |
| **Pi 5** | Everyday gateway over Gigabit Ethernet | Use Raspberry Pi OS Bookworm (12) or later. Keep the default kernel page size and check cooling and power. |
| **Zero 2 W** | Light workloads with a Lite image | 512 MB RAM. Onboard Wi-Fi carries traffic in both directions. Prefer USB Ethernet and pay attention to power. |
| Pi 3, Pi 400, Pi 500, CM4, CM5 | Other compatible boards | Use a supported OS image. Compute Modules also depend on the carrier board's network port and driver. |

On other Debian-based machines, follow the [installation instructions](../README.en.md#installation) with `--check` to check system and kernel prerequisites. A pass only confirms the installation requirements.

## Automatic adjustments

QforPi reads available CPU cores and total memory visible to Linux. No board selection is required.

| Total system memory on a four-core device | Maximum nodes per failover batch | Xray memory setting |
| --- | ---: | --- |
| Up to 1200 MiB | 4 | Each `xray run` process gets `GOMEMLIMIT` equal to one third of total memory, rounded down to whole MiB. |
| Above 1200 MiB | 8 | Xray defaults |

There is also a limit of two simultaneous probes per available core. [Automatic failover](nodes.en.md#automatic-failover) checks batches in list order and prefers a node with working IPv6 within a batch when dual stack is relevant. It can take longer to check many unreachable nodes on small boards. This limit applies only to probes. Forwarding uses its usual concurrency.

`GOMEMLIMIT` is a soft target for Go's garbage collector. Actual memory use can exceed it. The setting applies to proxy startup, configuration checks and testing nodes. Keep other background services to a minimum on a Zero 2 W. Manual batch tests on [Nodes](nodes.en.md) check one node at a time. Filter the list first to shorten the run.

## Hardware status

Open **System** for CPU usage, memory, temperature and uptime since boot. The browser keeps the latest 60 samples per chart and starts over after a missing reading or a gap longer than 12 seconds. Reloading the page clears the charts. For longer observations, use the [soak test](#long-runs-on-a-physical-pi).

**System → Raspberry Pi** lists the model and hardware details. The running kernel sets the page size. A Pi 5 may show 16 KiB. AES and PMULL indicate available CPU instructions. Their use depends on the protocol and cipher. QforPi leaves the node selection to you.

Low voltage and CPU capping or throttling appear separately. A past warning can remain visible after a current one clears. Without a firmware reading, QforPi tries to read the latest kernel voltage alarm. Zero boards lack a low-voltage detector, so a missing alarm offers no assurance about the supply. Unavailable values appear as **Unknown**. See [Slow connections](troubleshooting.en.md#slow-connections).

## Measuring speed

Use the same wired client and speed test service close together in time. Compare direct and proxied access, running each three times and taking the median. Confirm that the proxied test went through the chosen node. Record the node protocol, network adapter, temperature and any throttling.

### Local transfer test

To compare overhead between machines, [prepare the network test environment](development.en.md#tests) on an idle Linux test host and run the command below. It recreates the `q-inet`, `q-router`, `q-pi`, `q-client` and `q-other` network namespaces. Keep it off a live gateway.

```sh
sudo python3 tests/network.py /path/to/xray /path/to/rules throughput
```

The client, gateway, node and website run on one host. Each transfer downloads 20 MiB over a single HTTP connection through VLESS + REALITY + Vision. Timing starts when opening the connection and stops at the final byte, excluding the wait for connection closure. The test repeats three times, verifies size and exit address and reports the median rate and both processes' resident memory at the end. These results exclude the physical network adapter and internet link. HTTPS performance may differ.

### Long runs on a physical Pi

Run `tests/soak.py` on an idle Pi to watch for throttling or sustained memory growth. It uses the same dependencies, network namespaces and transfer method as above. It refuses to start if a test namespace already exists. Avoid running it alongside a live gateway or other network tests.

Choose one of the following commands. The default takes one sample. The second command runs for about an hour with roughly 60 seconds between sample starts and writes one JSON object per line to `measurements.jsonl`.

```sh
sudo python3 tests/soak.py /path/to/xray /path/to/rules
sudo python3 tests/soak.py /path/to/xray /path/to/rules --minutes 60 --interval 60 > measurements.jsonl
```

For each sample, `http_mbit_s` is the median speed of three 20 MiB downloads. Compare early and late samples for speed, temperature, whole-host CPU usage during transfers, low voltage and throttling. Check resident memory in `qforpi_rss_bytes` and `xray_rss_bytes`. Hardware details include the reported board model and page size. A `null` value means unknown. There may be idle time between samples. These figures cannot predict sustained full-load behavior or home broadband speed.

When sharing results, include the board, OS, kernel, Xray and QforPi versions, power supply, cooling and test duration so others can reproduce the run.

### Reading CI results

[CI run summaries](https://github.com/PVQQ/QforPi/actions/workflows/ci.yml) list local transfers on native ARM64 and x86-64 runners and boot tests in virtual machines. No physical throughput results for the Pi 4B, Pi 5 or Zero 2 W are available here yet.

Starting with v0.5.0, the ARM64 guests launch a dual-stack probe process with three listeners per node, one for HTTPS and two for IPv6 destinations. The 512 MiB guest checks 4 nodes and 12 listeners. Each 2 GiB guest checks 8 nodes and 24 listeners. As of v0.6.0, this offline check also keeps the shipped dashboard in memory and previews an IP route using the local rule database.

These [ARM64 VM results for the v0.6.0 candidate](https://github.com/PVQQ/QforPi/actions/runs/51961198051/job/160654644202) measure resident memory for the Xray probe process alone when all listeners are ready. Forwarding traffic adds other costs.

| Four-core ARM64 VM | Kernel page size | Nodes | Probe listeners | Soft memory limit | Probe process RSS |
| --- | --- | ---: | ---: | ---: | ---: |
| 2 GiB | 4 KiB | 8 | 24 | Default | 33.9 MiB |
| 2 GiB | 16 KiB | 8 | 24 | Default | 30.5 MiB |
| 512 MiB | 4 KiB | 4 | 12 | 154 MiB | 29.6 MiB |

See Raspberry Pi's [Pi 5 requirements](https://www.raspberrypi.com/products/raspberry-pi-5/), [OS images](https://www.raspberrypi.com/software/operating-systems/) and [power supply warnings](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#power-supply-warnings).
