# Code and tests

[Home](../README.en.md) · [简体中文](development.md)

QforPi uses the Python 3.9+ standard library and needs no compilation. The installer places the program in `/opt/qforpi`, prepares Xray and the rule files and installs a systemd service. Settings live in `/etc/qforpi`.

## Where to start

The main loop in `qforpi/service.py` compares the saved settings with the running state and updates the parts that differ. Network and firewall changes trigger checks. In steady state it reads the device list every five seconds and performs a full check every minute.

| Files | Responsibilities |
| --- | --- |
| `qforpi/nodes.py`, `qforpi/config.py` | Parse nodes, validate settings and build Xray outbounds and configurations. |
| `qforpi/geo.py`, `qforpi/rules.py` | Read GeoIP and Geosite files and generate nftables rules. |
| `qforpi/system.py`, `qforpi/netlink.py` | Manage interfaces, kernel settings, routes and firewall rules. Receive kernel notifications. |
| `qforpi/core.py`, `qforpi/failover.py` | Manage Xray processes, batch probes, failover and recovery. |
| `qforpi/fetch.py`, `qforpi/names.py` | Handle downloads, DNS queries, probes and node hostname resolution. |
| `qforpi/ra.py` | Send IPv6 router advertisements and check client replies and DNS advertised by other routers. |
| `qforpi/dhcp.py`, `qforpi/devices.py` | Assign IPv4 addresses, apply device rules and track traffic. |
| `qforpi/direct.py`, `qforpi/updates.py` | Restore direct access from the CLI and update subscriptions, rules and programs. |
| `qforpi/journal.py`, `qforpi/health.py` | Record events and errors and read CPU, memory, temperature and power status. |
| `qforpi/store.py`, `qforpi/files.py` | Save settings, handle backups and restores and write files. |
| `qforpi/api.py`, `qforpi/web.py`, `web/` | Provide the API, authentication, web server and frontend. |

Web text lives in `web/labels.tsv`. The tab-separated columns are key, English, Simplified Chinese and Traditional Chinese.

### Dual-stack behavior

`config.proxy_aaaa` decides whether to request AAAA records based on the effective IPv6 mode, proxy DNS, `proxyAAAA` and node connectivity. Older settings without that field default to `auto` and keep their previous LAN IPv6 mode. `fetch.has_ipv6` queries two IPv6 destinations in parallel over the node. A valid TCP DNS response from either is sufficient. The service discards results from a previous node or process and may reload Xray when the automatic DNS policy changes. See [DNS for proxied names](routing.en.md#dns-for-proxied-names) and [automatic failover](nodes.en.md#automatic-failover).

## Tests

Run the unit and web interface tests from the repository root. The latter use built-in Node.js modules.

```sh
python3 -m unittest discover -s tests
node --check web/app.js
node tests/panel.js
bash -n install.sh
```

### Local network tests

`tests/network.py` builds a main router, two clients, the Pi gateway, a node server, DNS and websites in Linux network namespaces. It sends packets and verifies the exit path, covering node protocols, routing, DNS, IPv6, failover, blocking on failure and restart recovery.

**Use an idle Linux test host.** The tests need root, network namespaces, nftables and TPROXY. They recreate `q-inet`, `q-router`, `q-pi`, `q-client` and `q-other`. Keep them separate from other network tests and live gateways. Leave Python assertions enabled by omitting `-O` and unsetting `PYTHONOPTIMIZE`.

1. Install Python 3, nftables, iproute2, iptables, radvd, udhcpc, OpenSSL, procps, ca-certificates and util-linux.
2. Prepare an Xray executable for your architecture and a rules directory containing `geoip.dat` and `geosite.dat`. The [CI workflow](../.github/workflows/ci.yml) shows which versions to use and how to obtain them.
3. If the `qforpi` account is missing, run `sudo useradd --system qforpi`. Allow it to traverse the parent directories, execute Xray and read the rule files.

Use the first command for the full suite or the second for individual tests.

```sh
sudo python3 tests/network.py /path/to/xray /path/to/rules
sudo python3 tests/network.py /path/to/xray /path/to/rules split ipv6 dualstack
```

The `dualstack` case covers all three proxy DNS policies, IPv6 upstream resolvers, the loss of one probe target and status after disabling the proxy. Kernels without IPv6 skip the relevant cases. The single `throughput` test and repeated samples with `tests/soak.py` use the same environment. See [Local transfer test](hardware.en.md#local-transfer-test) for commands and interpretation.

### Continuous integration

GitHub Actions runs the full network suite on ARM64 and x86-64 under Debian 13, with system-specific subsets on x86-64 under Debian 11, Debian 12 and Ubuntu 22.04. A separate ARM64 job runs dual-stack checks and a short series of repeated transfers.

Containers share the host kernel. To cover different page sizes, `tests/arm-pages.sh` boots Debian's `linux-image-arm64` and `linux-image-arm64-16k` under QEMU. `tests/arm-guest.py` checks the actual page size and probe concurrency, loads rules as the installed Xray user, launches the dual-stack probe and waits for all three listeners per node. The 512 MiB guest checks 4 × 3 listeners and the 2 GiB guests check 8 × 3 each. The Actions summary reports the results. These guests do not model the Pi's network adapter, power supply or firmware.

## Releasing a version

1. Set `VERSION` to the new version, such as `0.5.0`, and include both Chinese and English release notes in `docs/releases/v0.5.0.md` in the same change. Test before merging.
2. After a push to `main`, CI waits for unit tests and every network job to pass. It automatically creates a tag and GitHub Release only when the push changes `VERSION`, the corresponding notes file is present and nonempty, and `main` still has the tested version number. Existing tags are preserved.
3. Verify that the tag points to the tested commit. The web updater still reads `VERSION` from `main`, and the installation command downloads from `main` too. Users may see the update as soon as the change is merged.

A fresh install tries the latest Xray first and falls back to `XRAY_TESTED` in `install.sh` if needed. Run the full network suite against the candidate before changing that value.
