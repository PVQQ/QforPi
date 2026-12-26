# Routing, DNS and IPv6

[Home](../README.en.md) · [简体中文](routing.md)

Start with the defaults. Choose global routing on **Overview**, manage DNS, IPv6, UDP, rule files and update schedules on **Network**, and set individual policies on **Devices**.

## Applying and reverting changes

**Overview** and **Network** share one draft. The bar at the bottom counts edits across both tabs. Select **Undo** to discard those edits or **Apply** to submit them together. Switching tabs keeps the draft. Closing the page may lose it. Turning on the proxy with unsaved edits prompts you to apply them as part of startup.

**When the 90-second countdown appears, verify access from a device using the Pi.** Try one site that should connect directly and one that should use the node. Once the proxy is running and both paths work as expected, select **Keep settings**. Select **Revert now** to go back. The Pi restores the previous settings when time runs out, even if the page closes or loses its connection.

| Action | When it is saved |
| --- | --- |
| With the proxy enabled, including while starting or waiting for a route, use **Apply** to change routing, DNS, IPv6, UDP, QUIC or the failure policy | The whole submission is a trial until confirmed. |
| Change only startup, failover, download preferences, update schedules or rule file URLs | Saved immediately. |
| Save with the proxy off or turn it on from the off state, including first use | Saved immediately without a countdown. |
| Switch nodes manually with **Use**, change a device policy or DHCP, update rule files or restore a backup | Each has its own controls outside this trial. |

During a trial, confirm or revert before making further changes. Downloading a backup returns the last committed configuration. Restarting the service or rebooting the Pi drops unconfirmed changes. Turning the proxy off restores the previous settings and leaves the proxy off.

**Editing from another device** updates untouched fields here. If both screens change the same field, the page lists the conflicts. **Use saved values** updates only those fields. **Keep my edits** preserves your draft for review before you select **Apply**. The Pi rejects a submission if settings changed again just before it arrived. Review the updated values and retry.

## Routing modes

Choose a mode under **Overview → Routing**.

| Mode | Behavior |
| --- | --- |
| Bypass mainland China (default) | Connect directly to mainland Chinese domains and IPs. Send other traffic through the node. |
| Global proxy | Proxy public traffic and DNS. Ignore the exception lists. |
| Custom | Use your two lists. **Other domains and IPs** sets the default for everything else. |

LAN connections stay direct. Connections to the known addresses and ports of your own nodes also bypass the proxy, so a phone running a proxy client can reach them without using a second proxy.

In **Exceptions**, add one entry per line to **Always direct** or **Always proxied**. The proxy list takes priority if both match. Each list holds up to 512 entries and 16 KB.

| Example | Matches |
| --- | --- |
| `example.com` | A domain and its subdomains |
| `203.0.113.0/24`, `2001:db8::/32` | IPv4 or IPv6 networks. A single IP also works. |
| `geosite:netflix` | A category of domains |
| `geosite:google@cn` | Domains with a particular attribute in a category |
| `geoip:telegram` | A category of IP addresses |

See the MetaCubeX [Geosite](https://github.com/MetaCubeX/meta-rules-dat/tree/meta/geo/geosite) and [GeoIP Lite](https://github.com/MetaCubeX/meta-rules-dat/tree/meta/geo-lite/geoip) lists. QforPi checks that the installed files contain the categories you use when saving.

In **Bypass mainland China**, the kernel can forward mainland IP traffic directly to save CPU. With a domain or Geosite entry in **Always proxied**, an IP address alone is insufficient to make that decision. Xray must handle mainland traffic too, and the **Allow QUIC** setting applies to it. IP addresses and ranges alone keep kernel forwarding available.

### Route preview

Under **Network → Route preview**, enter a single domain, IPv4 or IPv6 address and select **Check**. For example, try `example.org`, then test an IP separately. Omit schemes, paths and ports.

The Pi searches the submitted rules and local GEO files. It ignores unsaved edits, makes no connection to the target and skips DNS resolution. A domain checks domain rules and an IP checks address rules. Unmatched destinations use the default rule.

Regular expressions or missing categories can lead to a warning or an unknown result. Device policies, the actual resolved IP, a domain from the connection or node-server exceptions can change the path. To verify an exit, test on the client itself and see [Exit addresses and DNS](troubleshooting.en.md#exit-addresses-and-dns).

## Per-device rules

Changes on **Devices** apply to new connections immediately.

- **Follow the rules** uses your routing settings. This is the default.
- **Always proxy** sends mainland sites through the node too.
- **Always direct** bypasses the proxy for devices such as TVs and home appliances.

QforPi identifies devices by MAC address, so a new IP keeps the same rules. A rotating private Wi-Fi address may cause a device to lose its name and rules. You can choose a fixed private address just for your home Wi-Fi.

In **Custom** mode with direct access as the fallback, an **Always proxy** device might receive incorrect addresses from direct DNS. QforPi tries to connect using the domain name in the connection. This can break a REALITY client running on that device.

## DNS

While the proxy runs, QforPi handles ordinary DNS queries that pass through the Pi on TCP or UDP port 53, except for **Always direct** devices. If you enter the main router as DNS, requests can reach it directly on the LAN. Browser Secure DNS and phone Private DNS can also bypass QforPi and affect domain-based routing.

| **Network → DNS** | Who contacts this server | Default |
| --- | --- | --- |
| Direct DNS (`local`) | The Pi looks up direct domains and the hostnames of node servers. | `223.5.5.5` |
| Proxy DNS (`remote`) | Lookups for proxied domains go through the node. | `1.1.1.1` |

Both fields accept one IPv4 or IPv6 address, such as `2606:4700:4700::1111`. Enter only the address, without brackets, port, interface name or protocol. The Pi itself must reach an IPv6 direct resolver. The node must reach an IPv6 proxy resolver. Use an IPv4 proxy resolver if the node lacks IPv6 connectivity.

**The server's address and the records it returns are independent.** A DNS server reached over IPv4 can return IPv6 addresses. The default servers work for dual-stack lookups.

- Names ending in `.lan`, `.local` or `.home.arpa` and names without a dot go to the main router.
- If the startup probe finds that the node cannot forward UDP DNS, QforPi switches to TCP. If lookups slow down later, try **Proxy DNS over TCP only**.
- With an active IPv6 Proxy DNS server, [automatic failover](nodes.en.md#automatic-failover) requires a successful DNS query over TCP to that specific server. This applies regardless of LAN IPv6 mode or the policy for proxied names. Even an A-only lookup needs a working path to that server.
- With the proxy off or a device set to **Always direct**, queries sent to the Pi's IPv4 address go to Direct DNS unless the Pi runs its own DNS service. If Direct DNS is an IPv6 address, QforPi uses the main router's IPv4 DNS instead. Make sure the router answers DNS queries.

**Network → DNS → Advanced settings** contains **Proxy DNS over TCP only**, **Connect by the domain name** and **Keep the DNS server of this Pi**. The first option appears when UDP proxying is enabled.

If a device has fixed DNS settings and gets incorrect addresses, try **Connect by the domain name**. QforPi uses the name from the TLS handshake to connect. This affects all devices handled by the proxy. Leave it off if one runs its own REALITY client.

### DNS for proxied names

An A record supplies an IPv4 address and an AAAA record supplies an IPv6 address. **Proxied domains** (`proxyAAAA`) controls AAAA lookups for names resolved through the node. Direct domains keep their own DNS policy.

| Setting | When QforPi looks up AAAA for proxied names |
| --- | --- |
| Automatic (`auto`, default) | When QforPi is routing LAN IPv6 and the active node passes its IPv6 check |
| IPv4 only (`ipv4`) | Never. Query A records only, as in earlier releases. |
| IPv4 and IPv6 (`dual`) | Whenever QforPi is routing LAN IPv6, even if the node fails its IPv6 check |

**Block** and **Not managed** both leave proxied AAAA lookups off. In Custom mode with direct fallback and an empty **Always proxied** list, proxy DNS is unused. If no device is set to **Always proxy** either, QforPi skips the node IPv6 probe. Even with AAAA enabled, a site must publish an IPv6 record for you to get an answer.

QforPi sends DNS queries over TCP to several IPv6 destinations through the node. One valid response is enough to pass the check. Individual sites can still be unreachable. Conversely, if the node blocks these probes, automatic mode can return only IPv4 addresses even when some IPv6 sites work.

If the LAN loses its IPv6 default route or usable address, QforPi allows about a minute for prefix renewal. A longer outage suspends proxied AAAA lookups in both Automatic and IPv4 and IPv6 modes until LAN IPv6 returns.

**IPv4 and IPv6** changes DNS lookups only. It cannot give the node IPv6 connectivity or lift forwarding restrictions after a failed probe. A confirmed change in the automatic DNS policy can reload Xray and briefly interrupt existing proxy connections. Devices may keep using cached answers for a while.

### Pi-hole or AdGuard Home on the Pi

By default QforPi intercepts DNS ahead of the local filtering service. To keep using that service, do the following.

1. Under **Network → DNS → Advanced settings**, turn on **Keep the DNS server of this Pi** and apply the change. This option appears when QforPi detects a DNS server on the Pi.
2. Set the only upstream in Pi-hole to `192.168.1.5#19532`. In AdGuard Home, use `192.168.1.5:19532`. Substitute your Pi's address, even if the service runs in Docker.
3. Keep the Pi's address as the DNS server on each device.

Port `19532` works only while the proxy is running. Switch the filtering service back to a normal upstream before disabling the proxy.

## Games, calls and QUIC

UDP goes through TPROXY by default. Games and calls also need a node that supports UDP. When UDP interception is off, ordinary UDP traffic goes direct.

QUIC (UDP 443) is blocked by default. Browsers usually switch to TCP. Proxied QUIC requires re-encrypting each packet, which can increase CPU use. In **Bypass mainland China**, mainland QUIC forwarded directly by the kernel is unaffected. With UDP interception off, QforPi restricts QUIC when traffic still needs the proxy to avoid bypassing it.

## IPv6

**An IPv4 gateway is required.** Use the main router as the Pi's own IPv4 gateway. Set each client's IPv4 gateway and DNS to the Pi. Devices keep the IPv6 addresses supplied by the main router.

Changing the IPv4 gateway alone leaves a device's IPv6 default route untouched. Once the Pi has a usable IPv6 address and default route, it sends individual router advertisements (RAs) to devices sending internet-bound IPv4 traffic through it. The advertisements give the Pi preference. Other devices and **Always direct** clients are excluded. Allow a few seconds after connecting. QforPi withdraws its advertisements after about 15 minutes without IPv4 traffic through the Pi or when the proxy is turned off.

| **IPv6 from the LAN** | Behavior |
| --- | --- |
| Route like IPv4 (default) | Manage IPv6 using the routing and device rules. Works with [DNS for proxied names](#dns-for-proxied-names) for automatic dual stack. |
| Block | Try to route devices through the Pi and block public IPv6. Apps usually fall back to IPv4. IPv6-only sites become unavailable. |
| Not managed | Devices keep using the main router for IPv6. This can bypass the proxy and reveal your home network's public address. |

If the node fails its IPv6 check, QforPi rejects managed IPv6 connections that require the proxy. Apps with IPv4 support usually fall back. In **Bypass mainland China**, mainland IPv6 addresses eligible for direct kernel forwarding remain reachable. A limited node result alone says little about the IPv6 connection at home.

### Check IPv6 and DNS

Visit a public site from the device, then select **Devices → Check IPv6 and DNS**. The shortcut with the same name under **Overview → Current network** takes you to **Devices**. Select the button there to start the check. Read each part separately.

- **Recent traffic** indicates whether the Pi saw IPv6 traffic from this device in the last 15 minutes. A sent advertisement only confirms that the Pi notified the device.
- **The current check** looks for a test reply through the Pi. This result expires after one minute. If an IPv6 address is missing, the Pi tries to discover it once more. A reply only to the local test may mean the device chose another router or a firewall blocked the other test. No reply leaves the result unknown. Windows Firewall can affect these results.
- **Routing and DNS** checks for high-preference IPv6 default routes seen by the Pi and listens for DNS servers in router advertisements (RDNSS) for about two seconds. Repeated checks within 30 seconds listen passively. Another advertised DNS server may or may not be used by the client. With no valid advertisement, the result is unknown. Even when none of the observed advertisements lists another DNS server, DHCPv6, manual DNS and encrypted DNS remain possible.

If the results disagree with what you see on the device, verify the IPv6 exit address on a proxied site. Then [check route preference, RA Guard and DNS](troubleshooting.en.md#traffic-bypasses-the-proxy).

## What happens when the proxy fails

A node may be unreachable while Xray keeps running. Connections that need that node fail without switching to direct access. You can enable [automatic failover](nodes.en.md#automatic-failover).

During startup, node changes and upgrades, QforPi temporarily holds traffic that needs the proxy. When enabling the proxy, existing direct sessions may drop once. Apps reconnect under the new rules.

If the proxy cannot start, for example because of a bad configuration or damaged rule files, QforPi temporarily allows direct connections by default. The web interface shows the cause and QforPi retries periodically.

### Blocking direct fallback

Choose a policy under **Overview → When the proxy cannot run**.

| Setting | Proxy fails to start or Xray crashes repeatedly | QforPi service itself crashes |
| --- | --- | --- |
| Connect directly (default) | Connect directly until the proxy recovers. | Connect directly while the system tries to restart the service. |
| Go offline until it is back | Keep blocking. | Block for five minutes, then allow direct access if the service is still down. |
| Never connect directly | Keep blocking. | Keep blocking until recovery or manual intervention. |

Both blocking options still allow **Always direct** devices. In **Bypass mainland China**, mainland IPs eligible for direct kernel forwarding may remain reachable. DNS is blocked, so sites requiring a lookup usually fail.

To restore direct connections, turn off **Enable QforPi**. If the page is unavailable, run this on the Pi.

```sh
sudo qforpi direct
```

Normally the proxy stays off after a reboot and DHCP on the Pi keeps running. If program files are damaged, the command tries to unblock clients first. Follow its instructions to restore DHCP and reinstall. Explicitly running `sudo systemctl stop qforpi` also removes the block. With a blocking policy, normal service restarts, upgrades and shutdowns retain the block during the transition.

Keep the following limitations in mind.

- With `net.ipv4.ip_forward=1` permanently enabled, traffic may go direct between boot and QforPi startup.
- If the Pi loses power or the service stays down, devices can switch back to the main router for IPv6. The normal router lifetime is 15 minutes, or two and a half hours with **Never connect directly**. To prevent that fallback, restrict IPv6 separately on the main router or client.
- Unreadable saved settings make QforPi treat the proxy as disabled and show a warning. If program files are damaged, rebooting may also leave clients without forwarding. Rerun the [installer](../README.en.md#installation).
- The policy covers TCP and UDP. Other protocols such as ping normally travel directly.

## How packets travel

nftables first identifies LAN addresses, known node endpoints and mainland IP ranges eligible for direct forwarding. The Pi translates source addresses for forwarded outbound connections to keep replies on the same path. Some main routers drop connections with asymmetric paths.

TPROXY passes the remaining traffic that needs routing decisions to Xray, which selects an outbound by domain and IP. Xray runs under a dedicated low-privilege account with transparent listeners on loopback addresses.
