# Nodes and subscriptions

[Home](../README.en.md) · [简体中文](nodes.md)

## Add a node

On **Nodes**, select **Add subscription** and paste an HTTPS subscription URL. QforPi reads one node link per line, optionally wrapped in Base64. If your provider offers several formats, choose the generic or V2Ray subscription. Clash, sing-box and JSON configuration files cannot be imported as subscriptions.

Without a subscription, switch the group to **Manual** and paste one link per line. Select **Add node** to enter fields yourself.

For features outside the form, choose **Xray JSON** under **Protocol**. Paste one item from the Xray `outbounds` array. QforPi asks Xray to validate it before saving.

You can add up to 16 subscriptions, 1 MiB per subscription, 256 nodes per group and 512 nodes in total.

Hide links, UUIDs and passwords before sharing a screenshot. These details can grant access to your nodes.

## Supported protocols

| Protocol | Link | Notes |
| --- | --- | --- |
| VLESS | `vless://` | REALITY, TLS, Vision and VLESS encryption |
| VMess | `vmess://` | |
| Trojan | `trojan://` | |
| Shadowsocks | `ss://` | Includes the 2022 family. Plugins such as obfs and v2ray-plugin are unsupported. |
| Hysteria2 | `hysteria2://`, `hy2://` | Salamander obfuscation and port hopping |
| WireGuard | `wireguard://` | |
| SOCKS5 | `socks://` | |
| HTTP | Manual entry only | No UDP |

The first four can use RAW (TCP), XHTTP, WebSocket, gRPC, HTTPUpgrade and mKCP transports.

The import result explains skipped nodes. Common causes include TUIC, AnyTLS, SSR and Hysteria 1, which Xray does not support. Xray also removed the legacy HTTP/2 and QUIC transports. It refuses unencrypted VLESS and Trojan connections to public servers, so those entries are skipped too.

## Certificate errors

Some links request `allowInsecure=1` or `insecure=1` to skip certificate verification. Recent Xray versions removed this option. A node with a certificate problem may therefore fail.

Open **Details** and choose **Trust it** to pin the certificate the server presents at that moment. Only do this on a network you trust. If the server changes certificates, use **Read it again** in the same place.

For UDP-based nodes such as Hysteria2 and mKCP, ask your provider for the certificate's SHA-256 fingerprint and paste it into **Certificate SHA-256**. If you own the server, run the following command there.

```sh
openssl x509 -in certificate.pem -outform der | sha256sum
```

## Test and switch

On **Overview**, select **Change** or the saved node name to open the node list. Search by name or protocol, or use the protocol filter. Select a star to mark a node and **Favorites** to show only starred nodes. Your browser stores the IDs of your favorites. You may need to mark them again if you switch browsers, clear site data or the node ID changes.

**Test** opens Google through the node. The time in milliseconds includes the HTTPS handshake and response. A separate badge reports the IPv6 result.

| Badge | Meaning |
| --- | --- |
| IPv6 | An IPv6 path was reachable. |
| IPv6 ? | The IPv6 check failed. The node or network might block the probe destinations. |
| No badge | Untested, HTTPS failed, or IPv6 capability is unknown. |

Some nodes allow only one session. For such an active node, QforPi reuses the live connection and its latest IPv6 result. Select a latency value to test again.

**Test all** checks the nodes matching the current filters when you start the batch. It tests one at a time and displays progress. After **Stop**, the current request can still finish. **Lowest latency** sorts within each group and puts untested and unreachable nodes last. The order refreshes when the batch ends. Filters, favorites and sorting leave the failover order unchanged.

**Use** selects the node immediately. Switching a running proxy can briefly interrupt proxied connections. If Xray rejects the new node, QforPi keeps the previous selection and displays the reason.

Editing a subscription node saves a copy under **Manual**. Subscription updates leave the copy alone.

When a provider changes the selected node's address or credentials, QforPi looks for a single replacement with the same name in that subscription. If none matches, several match, or Xray rejects the replacement, QforPi keeps the old copy until you choose another node.

## Automatic failover

This is off by default. On **Overview**, enable **Use another node when this one fails** and select **Apply**.

QforPi periodically checks the active node. After three consecutive failed health checks, it rechecks the active node and searches for alternatives in batches. A single timeout does not trigger a switch.

- The default requirement is an HTTPS request to Google through the node.
- When Proxy DNS is in use and its address (`remote`) is IPv6, the node must also receive a DNS reply over TCP from **that specific resolver**. This applies to the active node, standby candidates and the original node during recovery, regardless of the LAN IPv6 mode or an **IPv4 only** [DNS policy](routing.en.md#dns-for-proxied-names). A manual **Test** can still pass. It checks HTTPS and public IPv6 destinations and skips the extra check for this specific upstream.
- A separate multi-target IPv6 probe checks dual-stack connectivity. Failure of this probe alone does not trigger failover.

QforPi checks standby candidates in batches, in list order.

1. If no node in a batch passes the required checks, continue to the next batch. Keep the current node if all batches fail.
2. Stop at the first batch with a healthy candidate. When QforPi routes LAN IPv6 and proxied lookups allow IPv6, prefer candidates in this batch that also pass the multi-target IPv6 probe.
3. If none has dual-stack connectivity or the dual-stack preference is off, use the first healthy candidate. Break ties in list order.

[CPU and memory](hardware.en.md#automatic-adjustments) affect batch size. QforPi does not continue to later batches in search of a faster or dual-stack node.

After the original node stays healthy for a while, QforPi switches back and checks IPv6 again. Repeated failures increase the wait before switching back. Typically new connections use the original node and existing ones continue through the standby. Incompatible outbound configurations, DNS transport changes or a change in the automatic dual-stack policy may require an Xray reload and briefly interrupt connections.

## Automatic updates

Under **Network → Updates**, schedule subscriptions and rules independently for every day, every three days or every week. Select **Apply**. Both schedules default to off. Updates run only while the proxy is active. QforPi catches up on missed runs and retries failed downloads after an hour.

**Download through** applies to subscriptions, rules and updates to QforPi and Xray. **Automatic** tries the active node first and falls back to direct access. With the proxy off, it downloads directly. **Direct only** always uses a direct connection. **Proxy only** prevents direct downloads, so the proxy must be running even to add a subscription.
