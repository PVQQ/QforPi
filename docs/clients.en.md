# Phones and computers

[Home](../README.en.md) · [简体中文](clients.md)

Keep your current Wi-Fi connection. Change only the IPv4 and DNS settings for that network. This guide uses `192.168.1.1` for the main router and `192.168.1.5` for the Pi. If your addresses differ, open **Devices → Enter this on your phone or computer**. **Overview → Getting started → Set up a device** opens the same instructions.

Give each device its own unused IP, preferably outside the DHCP pool. If the router hands out addresses ending in 100 through 199, you might start at `192.168.1.20`.

Leave IPv6 on automatic. The Pi identifies devices by the IPv4 traffic they send through it, then sends them IPv6 router advertisements. Changing DNS alone is insufficient. Devices can receive DNS settings elsewhere, too. See [Check IPv6 and DNS](routing.en.md#check-ipv6-and-dns).

## iPhone and iPad

In **Settings → Wi-Fi**, tap the ⓘ next to your current network. Under **Configure IP**, choose **Manual**, enter the following values and save.

| Setting | Example |
| --- | --- |
| IP Address | `192.168.1.20` |
| Subnet Mask | `255.255.255.0` |
| Router | `192.168.1.5` |

Under **Configure DNS**, select **Manual**, remove the other servers, add `192.168.1.5` and save.

## Android

In Wi-Fi settings, open the current network's details. On some phones you need to press and hold its name. Change **IP settings** to **Static**.

| Setting | Example |
| --- | --- |
| IP address | `192.168.1.20` |
| Gateway | `192.168.1.5` |
| Network prefix length | `24` |
| DNS 1 | `192.168.1.5` |
| DNS 2 | Leave blank. If required, repeat `192.168.1.5`. Omit the main router. |

Search settings for **Private DNS** or **Encrypted DNS**. Turn it off for domain-based routing. It can send lookups past the Pi's resolver.

## Windows

Go to **Settings → Network & Internet** and open your active Wi-Fi or Ethernet connection. Select **Edit** next to **IP assignment**, choose **Manual** and enable IPv4.

Use `192.168.1.20` as the IP address and `192.168.1.5` for both the gateway and preferred DNS. Enter `255.255.255.0` for a subnet mask or `24` for a subnet prefix length. Disable DNS encryption if the option is present.

Windows may also use IPv6 DNS supplied by your main router. If some sites fail, see [Traffic bypasses the proxy](troubleshooting.en.md#traffic-bypasses-the-proxy).

## macOS

In **System Settings → Wi-Fi**, open **Details** for the current connection. For a wired connection, go to **Network → Ethernet → Details**.

Under **TCP/IP**, set **Configure IPv4** to **Manually**. Use `192.168.1.20` for the address, `255.255.255.0` for the subnet mask and `192.168.1.5` for the router. In **DNS**, remove other servers and add `192.168.1.5`.

## TVs and consoles

Select manual network configuration. Use `192.168.1.5` as both gateway and DNS. Pick an unused IP and use the same subnet mask as above.

## Find a device and check usage

Select **View devices** on **Overview** and search for part of a name, hostname, IP or MAC address. Icons are guesses based on names. Verify the MAC address before renaming a device.

- **Recently seen** filters by recent IPv4 activity through the Pi. A Wi-Fi client that sends no traffic through it may be absent.
- **Current speed**, **Today’s usage** and **30-day usage** sort by combined download and upload, highest first. Return to **Recent first** for a steadier list.
- **IPv6 warnings** shows clients whose router advertisement could not be sent and clients that answered only the local probe in the [current check](routing.en.md#check-ipv6-and-dns). Results expire after one minute. An empty list can mean too few replies.

A [device rule](routing.en.md#per-device-rules) applies to new connections immediately. Device rules and DHCP changes are outside the 90-second trial for network settings.

## Use the Pi for the whole network

Leave clients on automatic addressing. While the Pi is off, devices that depend on it will lose IPv4 internet access.

First, [set a static IP on the Pi](#set-a-static-ip-on-the-pi). Do this for either method below.

If the main router lets you customize the gateway it advertises over DHCP, set both the advertised gateway and DNS to `192.168.1.5`. Save and reconnect the devices. Leave the router's own internet settings alone.

Some ISP gateways lack this option. In that case, let the Pi assign addresses.

1. Disable DHCP on the main router.
2. Near the bottom of **Devices**, enable **Hand out addresses from this Pi**. QforPi checks for another DHCP server and reports its address if found. If you edit the address pool, select **Save**.
3. Disconnect and reconnect devices to Wi-Fi.

On this example subnet, the default pool runs from `192.168.1.100` through `192.168.1.199`. You can change it. QforPi tries to keep existing leases and checks for addresses already in use, including manually assigned ones.

To exempt one client from the proxy, choose **Always direct** under **Devices**. See [Per-device rules](routing.en.md#per-device-rules).

## Restore DHCP on the main router

- If you only changed the gateway and DNS advertised by the router, restore their previous values.
- If the Pi hands out addresses, disable **Hand out addresses from this Pi** first and immediately re-enable DHCP on the main router. Keep just one DHCP server on the LAN.

Set both IP and DNS back to automatic on any manually configured clients. Reconnect them. If the Pi has already failed, follow the [DHCP recovery steps](troubleshooting.en.md#dhcp-on-the-pi).

## Set a static IP on the Pi

Configure the address on the Pi itself and set its gateway to the main router, `192.168.1.1`. With just a DHCP reservation, the Pi still learns its gateway from the router. If the router hands out `192.168.1.5`, the Pi will try to use itself as its gateway.

Choose the method for your system. Replace `eth0` with your actual interface name. Changing the address can disconnect SSH. Be ready to reconnect at the new address.

### NetworkManager

Raspberry Pi OS 12 and later and Debian desktop installations generally use NetworkManager. Find the active connection name.

```sh
nmcli -t -f NAME,DEVICE con show --active
```

Substitute that name in both commands.

```sh
sudo nmcli con mod "Connection name" ipv4.method manual ipv4.addresses 192.168.1.5/24 ipv4.gateway 192.168.1.1 ipv4.dns 192.168.1.1
sudo nmcli con up "Connection name"
```

### dhcpcd

Raspberry Pi OS 11 usually uses dhcpcd. Append the following lines to `/etc/dhcpcd.conf`, then restart the Pi.

```
interface eth0
static ip_address=192.168.1.5/24
static routers=192.168.1.1
static domain_name_servers=192.168.1.1
```

### Netplan

Ubuntu Server generally uses Netplan. Check for existing default routes to avoid duplicates, then create `/etc/netplan/99-qforpi.yaml`.

```yaml
network:
  version: 2
  ethernets:
    eth0:
      dhcp4: false
      addresses: [192.168.1.5/24]
      routes:
        - to: default
          via: 192.168.1.1
      nameservers:
        addresses: [192.168.1.1]
```

Run the commands below. Press Enter to confirm if the connection works. Otherwise `netplan try` rolls back the active configuration after about two minutes. Fix or remove the file before rebooting, as it remains on disk.

```sh
sudo chmod 600 /etc/netplan/99-qforpi.yaml
sudo netplan try
```

## Verify the connection

Visit an internet site and look for the device and its traffic under **Devices**. Choose an IP lookup site that should be proxied under your rules and compare its result with the node's exit address. Use [Public IPs](troubleshooting.en.md#exit-addresses-and-dns) on the Pi for a reference, then check the phone or computer directly. If you have IPv6, check IPv4 and IPv6 separately. An IPv4-only result can be due to your [DNS policy for proxied names](routing.en.md#dns-for-proxied-names) or a site without IPv6.
