# QforPi

[简体中文](README.md) · English

Use a Raspberry Pi as a gateway for selected devices on your home network. Connect the Pi to your router, install QforPi and choose a proxy node in the web interface. On each device you want to proxy, set both the gateway and DNS to the Pi's address. Keep the same Wi-Fi network and leave other devices as they are.

QforPi uses the official [Xray-core](https://github.com/XTLS/Xray-core) with VLESS (including REALITY), VMess, Trojan, Shadowsocks, Hysteria2, WireGuard, SOCKS5 and HTTP. By default, mainland Chinese domains and IP addresses connect directly. Other destinations go through the node. You can add your own rules or set a policy for each device.

**Dual stack is automatic by default. An IPv4 gateway is still required.** If your LAN has IPv6, the Pi tries to route IPv6 for the same devices. When the node can also reach IPv6 destinations, proxied names can resolve to both IPv4 and IPv6 addresses. IPv4-only networks work too. See [Routing, DNS and IPv6](docs/routing.en.md#ipv6).

The web interface works on phones and computers. It uses your browser language to choose English, Simplified Chinese or Traditional Chinese. The screenshots show sample devices and nodes.

<p>
  <img src="docs/images/general.png" width="32%" alt="General tab with status, routing and failover">
  <img src="docs/images/nodes.png" width="32%" alt="Nodes tab with subscriptions and test results">
  <img src="docs/images/devices.png" width="32%" alt="Devices tab with speeds, usage and rules">
</p>

## Requirements

- **Raspberry Pi 4B or 5** for everyday use. Connect it to your router by Ethernet and install 64-bit Raspberry Pi OS Lite. The Pi 5 requires Bookworm (12) or later.
- **Zero 2 W** for lighter use. On low-memory boards, QforPi tests fewer nodes at once and sets a soft memory limit for Xray. Onboard Wi-Fi has to receive and retransmit each packet, which can limit throughput. Consider a USB Ethernet adapter.
- A Pi 3 or x86-64 mini PC can work too. Start with Raspberry Pi OS 11, Debian 11 or Ubuntu 22.04 or later, subject to board support. See [Hardware and performance tests](docs/hardware.en.md).

Have a working proxy node or subscription ready. The Pi and its clients should share a LAN. The Pi itself must use the main router as its IPv4 gateway.

## Installation

Connect to the Pi over SSH and run the following command.

```sh
curl -fsSL https://raw.githubusercontent.com/PVQQ/QforPi/main/install.sh | sudo bash
```

On the first install, save the web address (`管理页`) and random password (`管理密码`) printed at the end. The proxy starts out disabled.

If the Pi cannot reach GitHub, you can temporarily use a proxy on your computer. Allow LAN connections in the proxy app, then substitute your computer's IP address and proxy port below.

```sh
export https_proxy=http://192.168.1.10:7890
curl -fsSL https://raw.githubusercontent.com/PVQQ/QforPi/main/install.sh | sudo bash -s -- --proxy "$https_proxy"
```

You can also download the repository and run `sudo bash install.sh` from its root. The first install still downloads Xray and the rule files from GitHub. Add `--proxy` if needed.

To check the system without installing anything, run `sudo bash install.sh --check`. With the piped command, replace the final `sudo bash` with `sudo bash -s -- --check`. Use `--help` for other options.

## Getting started

This example uses `192.168.1.1` for the router and `192.168.1.5` for the Pi.

1. Reserve `192.168.1.5` for the Pi in your router's DHCP settings. Devices that use this gateway will lose connectivity if the Pi's address changes.
2. Open `http://192.168.1.5:8866` and sign in with the password from the installer. Under **Nodes**, [add a subscription or import a node](docs/nodes.en.md) and select **Use**. On **General**, turn on **Enable QforPi** and wait for **Running**.
3. Try one phone or computer first. In its current network settings, change IPv4 to manual and use the values below. For a different subnet, use the values on **Devices**.

| Device setting | Example |
| --- | --- |
| IP address | `192.168.1.20`, an unused address outside the DHCP pool |
| Subnet mask or prefix length | `255.255.255.0` or `24` |
| Gateway (Router on Apple devices) | `192.168.1.5` |
| DNS | Only `192.168.1.5` |

Visit a few sites. **Devices** shows the device's speed and data usage. Select **Check IPv6 and DNS** to investigate its IPv6 path. See [instructions for each platform](docs/clients.en.md) or [use the Pi for the whole network](docs/clients.en.md#use-the-pi-for-the-whole-network).

## Pausing and recovery

Turn off **Enable QforPi** to keep using the Pi as a gateway with direct connections. QforPi also falls back to direct access by default if the proxy cannot start. If the node becomes unreachable, you can [enable automatic failover](docs/nodes.en.md#automatic-failover). To prevent direct fallback, first read about [blocking options and limitations](docs/routing.en.md#blocking-direct-fallback).

**If the Pi loses power or network access, its clients lose IPv4 connectivity.** On devices you set up manually, return both IP and DNS to automatic. If you configured the whole network, [restore DHCP on the main router](docs/clients.en.md#restore-dhcp-on-the-main-router) first.

## Updates and removal

Check for updates under **System**. You can update QforPi and Xray separately. Rerunning the installer also upgrades QforPi and keeps your settings. If the proxy was running before the upgrade, the installer waits for both the web interface and the proxy to recover before removing the old version. If startup fails or the proxy times out, it tries to roll back.

Upgrading keeps your existing **IPv6 from the LAN** setting. The [DNS policy for proxied names](docs/routing.en.md#dns-for-proxied-names) introduced in v0.5.0 defaults to **Automatic**. Choose **IPv4 only** to retain the previous behavior for proxied names.

Use **System → Backup** to save or restore settings. The unencrypted backup includes subscription URLs and node keys. The web password is excluded. Keep the file private and check the proxy and DHCP status after restoring it.

Before uninstalling, return devices to the main router's gateway and DNS. Run only the commands you need.

| Task | Run on the Pi |
| --- | --- |
| Show status and the web address | `sudo qforpi status` |
| Reset the web password | `sudo qforpi passwd` |
| Disable the proxy and restore direct access if the page is unreachable | `sudo qforpi direct` |
| Change the web port | `sudo bash /opt/qforpi/install.sh --port 9000` |
| Remove QforPi and keep settings | `sudo bash /opt/qforpi/install.sh --uninstall` |
| Remove QforPi and its settings | `sudo bash /opt/qforpi/install.sh --uninstall --purge` |

## Security

The web interface uses HTTP. Passwords and settings travel unencrypted. Use it only on a trusted LAN and keep the management port off the public internet.

## Documentation

- [Phones and computers](docs/clients.en.md)
- [Nodes and subscriptions](docs/nodes.en.md)
- [Routing, DNS and IPv6](docs/routing.en.md)
- [Hardware and performance tests](docs/hardware.en.md)
- [Troubleshooting](docs/troubleshooting.en.md)
- [Code and tests](docs/development.en.md)

The web interface and parts of the routing logic come from [Q Lite](https://github.com/PVQQ/QLite). QforPi is licensed under [GPL-3.0](LICENSE). See [NOTICE](NOTICE) for third-party projects.
