# Troubleshooting

[Home](../README.en.md) · [简体中文](troubleshooting.md)

Start with the status at the top of **Overview**. In normal operation, **Overview**, **Devices** and **System** refresh about every three seconds. **Nodes** and **Network** refresh about every ten seconds. Periodic refreshes pause in a hidden browser tab and resume on return. A failed status request or about eight seconds without a response triggers **Disconnected**. The page shows when it last received data and retries. [Check the connection](#cannot-reach-the-web-interface) before relying on any cached status.

**Node latency** on **Overview** shows the last successful **Test Google** result for one minute. A change of node, network or service state clears earlier Google and DNS results. For a settings conflict or 90-second countdown, see [Applying and reverting changes](routing.en.md#applying-and-reverting-changes).

| Where to check | What it tests |
| --- | --- |
| Overview → Test Google | Can the active node complete an HTTPS request with a 204 response? |
| System → Diagnostics → Test DNS | Can the Pi's resolver find an IPv4 address for `www.google.com`? |
| Devices → Check IPv6 and DNS | Which path did test replies take? What IPv6 routes and advertised DNS servers can the Pi see? |
| Network → Route preview | Which local rule would route this domain or address? |
| System → Diagnostics → Public IPs | Which direct and proxied public addresses can the Pi reach the test service from? |
| System → Diagnostics → DNS path check | Can the gateway resolve names? Which upstream is expected and what other paths are possible? |

## Exit addresses and DNS

**Public IPs** asks permission to contact Cloudflare over HTTPS each time you run it. On confirmation, the Pi tests direct and proxied IPv4 and IPv6 separately. Cloudflare sees the public IP used on each path. The direct checks expose your home network’s public address even in global proxy mode. Cancel to skip these requests. The web interface never starts this test automatically.

With the proxy off, only direct paths are tested. **Unavailable** can indicate a missing route, a blocked service or a timeout. Failed proxy results never fall back to a direct address. These are the paths from the Pi and node to the test service. Check the actual destination on your phone or computer too. Hide public IPs before sharing screenshots.

**DNS path check** requires a running proxy. It queries `www.google.com` using the gateway resolver and checks LAN routes, DNS advertisements and client replies. **Expected resolver** is a prediction from the rules. A lookup may use a cache and cannot prove which upstream actually answered. Check client and filtering settings if you see other DNS servers, possible alternate routes or a local DNS service. Even a successful result cannot rule out browser Secure DNS, Private DNS or manual overrides. See [Check IPv6 and DNS](routing.en.md#check-ipv6-and-dns).

## View logs

**Errors** on **System** shows the source, count and most recent occurrence of each error. These in-memory records disappear on service restart. The diagnostic log on the same page includes versions, states, recent actions and counters. It omits addresses, node keys and browsing history. Review anything you share, especially screenshots and the following system logs.

```sh
sudo qforpi status
sudo journalctl -u qforpi -n 50
```

## Installation fails

| Problem | What to try |
| --- | --- |
| GitHub download fails | [Set a proxy](../README.en.md#installation) for both the initial download and the installer. |
| Missing nftables or TPROXY modules | Reboot after a kernel upgrade. On Ubuntu with the Raspberry Pi kernel, try `sudo apt install linux-modules-extra-raspi` and reboot. |
| Port in use | End the piped command with `sudo bash -s -- --port 9000`. |
| firewalld detected | Check if the firewall blocks forwarded traffic. QforPi handles common ufw and Docker forwarding exceptions automatically. |

## Cannot reach the web interface

Connect the phone and Pi to the same LAN. Guest Wi-Fi often isolates devices. Check the IP and port with `sudo qforpi status`. Enter the complete HTTP address in your browser, such as `http://192.168.1.5:8866`. Reset a forgotten password with `sudo qforpi passwd`.

## No internet after changing the gateway

1. Visit a public site from the device, then look for it on **Devices**. If missing, check the subnet, address conflicts and whether both the IPv4 gateway and DNS point to the Pi.
2. Temporarily turn off **Enable QforPi** to try direct access. If connectivity returns, check the node and Proxy DNS. Otherwise check the Pi's own connection first.
3. For **Waiting for network**, run `ip -4 route show default` on the Pi. It needs an IPv4 default route through your main router. An IPv6-only LAN cannot use this gateway setup. If the Pi uses itself as its gateway, [set a static IP](clients.en.md#set-a-static-ip-on-the-pi).
4. If lookups fail only with the proxy off, check **Direct DNS**. With an IPv6 direct resolver, queries sent to the Pi's IPv4 address fall back to the router's IPv4 DNS. If Pi-hole or another local service is present, check [its upstream first](routing.en.md#pi-hole-or-adguard-home-on-the-pi).

## Traffic bypasses the proxy

Use [Route preview](routing.en.md#route-preview) to check the domain and IP separately. Verify the device is not set to **Always direct**. Check its gateway and DNS. Temporarily disable other VPNs, proxy clients, Private DNS and browser Secure DNS. Reconnect to Wi-Fi and restart the app to avoid reusing old connections.

If only the IPv6 exit address is wrong, open a proxied IPv6 site on the device and select **Devices → Check IPv6 and DNS**.

- With the proxy off or IPv6 set to **Not managed**, devices may use the main router directly. **Routing rules active** only means the Pi is ready to handle traffic.
- If only the local test gets a reply, check the device's IPv6 default route and firewall. A switch running RA Guard might filter the Pi's advertisements. A high-preference advertisement from the main router may also lead devices to choose it. If you confirm a conflict, try setting the main router's preference to medium.
- If another router advertises DNS servers, check which ones the device actually uses. You can disable extra IPv6 DNS advertisements on the main router. No observed advertisement leaves the result unknown. Also check DHCPv6, manual DNS and encrypted DNS.
- If a device cannot use the Pi's IPv6 route, temporarily disable IPv6 on that device to compare. For incorrect DNS results, consider [connecting by domain name](routing.en.md#dns). Leave that setting off if a device runs its own REALITY client.

Interpret historical traffic, current test replies and DNS advertisements separately. See [Check IPv6 and DNS](routing.en.md#check-ipv6-and-dns).

## Proxied sites only have IPv4 or fail to open

On **Devices**, check **IPv6 from the LAN**, **Node IPv6 test** and **Proxied domains** separately.

- **Automatic** requires active IPv6 routing on the LAN and a successful node IPv6 check before requesting AAAA records for proxied names. If a retest is pending, wait for its result.
- **Limited** means the node failed the IPv6 check. Try another dual-stack node. Forcing **IPv4 and IPv6** can still return unreachable addresses. If some sites slow down after upgrading, try **IPv4 only**. Direct domains are unaffected.
- Both upstream DNS settings accept IPv6 addresses. If even IPv4 sites stop working after a change, try the default IPv4 resolvers. The Pi must reach Direct DNS and the node must reach Proxy DNS. An IPv4 resolver can return AAAA records too.

The site itself may support only IPv4. Compare with a known dual-stack destination. Reconnect the app and allow cached results to expire. See [DNS for proxied names](routing.en.md#dns-for-proxied-names).

## DHCP on the Pi

If **Hand out addresses from this Pi** fails, follow the message on the page.

- If the Pi still receives its address from the router, [set a static IP](clients.en.md#set-a-static-ip-on-the-pi).
- Check the main router, ISP gateway and mesh devices for another DHCP server. Confirm that changes were saved.
- Check for an existing service such as Pi-hole assigning addresses on the Pi. Keep one DHCP server active.

Clients may hold leases with the old gateway. Reconnect to Wi-Fi to renew them, then restart the device if needed.

If the Pi breaks, turn DHCP back on at the main router and reconnect devices. If the router's page is also unreachable, manually give a computer an unused address on the same subnet and use the main router as its gateway. Restore automatic addressing once the network recovers.

## Devices are offline by policy

The proxy could not run and [failure protection](routing.en.md#blocking-direct-fallback) took effect. Fix the error shown in the status area to restore connectivity. If temporary direct access is acceptable, change **When the proxy cannot run** to **Connect directly** and select **Apply**.

If the web interface is also down, run `sudo qforpi direct` on the Pi to disable the proxy and restore direct access. Read the errors with `sudo journalctl -u qforpi -n 50`. Rerun the installer if the program files are damaged.

## Nodes fail to connect

Test several nodes under **Nodes**. If they all fail, run `timedatectl` to confirm the clock is synchronized. Incorrect time after power loss can break handshakes.

If the direct DNS server fails to answer, try a resolver the Pi can reach directly, such as `119.29.29.29`. For a link containing `allowInsecure`, see [Certificate errors](nodes.en.md#certificate-errors). When Xray cannot run, look under the status message for the specific error.

## Slow connections

Try Ethernet first. Open **System → Raspberry Pi** during a download. Check the power supply and cable for low-voltage warnings. Check cooling if the CPU throttles as the temperature rises. Past warnings may have cleared. **Unknown** means no reliable reading is available. Pay particular attention to power on the Zero 2 W.

If CPU usage is high, leave **Allow QUIC** off. Check **CPU instructions**. Without AES or PMULL you can compare ChaCha20 and AES-GCM nodes. Run each several times on the same server and route, close together in time. See [Hardware and performance tests](hardware.en.md).

## Other software

Docker and ufw can coexist with QforPi. Pi-hole and AdGuard Home require [upstream configuration](routing.en.md#pi-hole-or-adguard-home-on-the-pi). Avoid enabling transparent proxy or TUN mode in v2rayA, sing-box or mihomo at the same time as QforPi. They compete for the same traffic.
