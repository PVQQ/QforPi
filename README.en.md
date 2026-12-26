# QforPi

[简体中文](README.md) · English

Use a Raspberry Pi as a gateway for selected devices on your home network. Connect the Pi to your router, install QforPi and choose a proxy node in the web interface. On each device you want to proxy, set both the gateway and DNS to the Pi's address. Keep the same Wi-Fi network and leave other devices as they are.

QforPi uses the official [Xray-core](https://github.com/XTLS/Xray-core) with VLESS (including REALITY), VMess, Trojan, Shadowsocks, Hysteria2, WireGuard, SOCKS5 and HTTP. By default, mainland Chinese domains and IP addresses connect directly. Other destinations go through the node. You can add your own rules or set a policy for each device.

**Dual stack is automatic by default. An IPv4 gateway is still required.** If your LAN has IPv6, the Pi tries to route IPv6 for the same devices. When the node can also reach IPv6 destinations, proxied names can resolve to both IPv4 and IPv6 addresses. IPv4-only networks work too. See [Routing, DNS and IPv6](docs/routing.en.md#ipv6).

**The v0.6.0 web interface** has five tabs along the bottom on phones and in the sidebar on desktop. The language and theme controls are at the top on phones and in the sidebar on desktop. Choose English, Simplified Chinese or Traditional Chinese and a light, dark or system theme. Save edits before switching languages. These preferences and favorite nodes stay in the current browser.

The screenshots use sample nodes, devices and traffic.

<p>
  <img src="docs/images/general.en.png" width="32%" alt="Overview on a phone with the active node, transfer rates and routing options">
  <img src="docs/images/nodes.en.png" width="32%" alt="Nodes, favorites and latency tests">
  <img src="docs/images/devices.en.png" width="32%" alt="Devices, data usage and IPv6 status">
</p>

<details>
<summary>View the desktop layout</summary>
<img src="docs/images/desktop.en.png" width="100%" alt="Desktop view with sidebar navigation and two columns">
</details>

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
2. Open `http://192.168.1.5:8866` and sign in with the password from the installer. In **Overview → Getting started**, select **Add nodes** to [add a subscription](docs/nodes.en.md#add-a-node), or import a single link under **Nodes**. Select **Use** beside a node.
3. Return to **Overview**, turn on **Enable QforPi** and wait for **Running**. Select **Test Google** to check an HTTPS request through the active node.
4. Try one phone or computer first. Select **Getting started → Set up a device** to find your gateway and DNS. In the device's current network settings, change IPv4 to manual and use the values below. For a different subnet, use the values on **Devices**.

| Device setting | Example |
| --- | --- |
| IP address | `192.168.1.20`, an unused address outside the DHCP pool |
| Subnet mask or prefix length | `255.255.255.0` or `24` |
| Gateway (Router on Apple devices) | `192.168.1.5` |
| DNS | Only `192.168.1.5` |

Visit a few sites. **Devices** shows the device's speed and data usage. Select **Check IPv6 and DNS** to investigate its IPv6 path. See [instructions for each platform](docs/clients.en.md) or [use the Pi for the whole network](docs/clients.en.md#use-the-pi-for-the-whole-network).

## Everyday controls

- **Overview** shows combined download and upload rates for recently seen devices. Select **Change** to switch nodes or **View devices** to find the busiest client. Reopen **Getting started** under **Current network**.
- Try [Network → Route preview](docs/routing.en.md#route-preview) to see which rule matches a destination. Check exit addresses and DNS paths under [System → Diagnostics](docs/troubleshooting.en.md#exit-addresses-and-dns).
- **Overview** and **Network** share the **Undo** and **Apply** controls. If a countdown appears after changing routing or DNS with the proxy enabled, verify connectivity on a client and select **Keep settings** within **90 seconds**. If time runs out, the Pi restores the previous settings. See [which changes are covered](docs/routing.en.md#applying-and-reverting-changes).

## Pausing and recovery

Turn off **Enable QforPi** to keep using the Pi as a gateway with direct connections. QforPi also falls back to direct access by default if the proxy cannot start. If the node becomes unreachable, you can [enable automatic failover](docs/nodes.en.md#automatic-failover). To prevent direct fallback, first read about [blocking options and limitations](docs/routing.en.md#blocking-direct-fallback).

**If the Pi loses power or network access, its clients lose IPv4 connectivity.** On devices you set up manually, return both IP and DNS to automatic. If you configured the whole network, [restore DHCP on the main router](docs/clients.en.md#restore-dhcp-on-the-main-router) first.

## Updates and removal

Check for updates under **System**. You can update QforPi and Xray separately. Rerunning the installer also upgrades QforPi and keeps your settings. If the proxy was running before the upgrade, the installer waits for both the web interface and the proxy to recover before removing the old version. If startup fails or the proxy times out, it tries to roll back.

Reload any open management tabs after upgrading to v0.6.0. Your **IPv6 from the LAN** setting and [DNS policy for proxied names](docs/routing.en.md#dns-for-proxied-names) carry over. Older configurations without a DNS policy for proxied names default to **Automatic**.

Use **System → Backup** to save or restore settings. The unencrypted backup includes subscription URLs and node keys. It excludes the web password, browser preferences and unconfirmed changes during a countdown. Keep the file private and check the proxy and DHCP status after restoring it.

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
