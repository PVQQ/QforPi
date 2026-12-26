# QforPi

简体中文 · [English](README.en.md)

把树莓派接到主路由上，就能给家里的手机和电脑当旁路由。装好 QforPi，在网页里选个节点，再把想用代理的设备的网关和 DNS 改成树莓派的 IP。Wi-Fi 还连原来的，其他设备也照常上网。

QforPi 用官方的 [Xray-core](https://github.com/XTLS/Xray-core) 转发流量，支持 VLESS（含 REALITY）、VMess、Trojan、Shadowsocks、Hysteria2、WireGuard、SOCKS5 和 HTTP。默认大陆域名和 IP 直连，其余走节点。也可以自己写规则，或给某台设备单独指定。

**默认自动双栈，仍需要 IPv4 网关。** 家里有 IPv6 时，树莓派会尝试接管这些设备的 IPv6。节点也能访问 IPv6 时，走代理的域名可以同时查到 IPv4 和 IPv6 地址。只有 IPv4 的网络照常用。详见[分流、DNS 和 IPv6](docs/routing.md#ipv6)。

**v0.6.0 管理页**在手机底部和电脑左侧提供「概览」「节点」「网络」「设备」「系统」五个入口。在手机顶部或电脑侧栏可以切换简体中文、繁体中文和英文，选择浅色、深色或跟随系统。切换语言前先保存修改。语言、外观和节点收藏只保存在当前浏览器。

以下截图使用示例节点、设备和流量数据。

<p>
  <img src="docs/images/general.png" width="32%" alt="手机上的概览，显示当前节点、上下行速度和分流设置">
  <img src="docs/images/nodes.png" width="32%" alt="节点列表、收藏和延迟测试">
  <img src="docs/images/devices.png" width="32%" alt="设备列表、流量和 IPv6 状态">
</p>

<details>
<summary>查看电脑端截图</summary>
<img src="docs/images/desktop.png" width="100%" alt="电脑管理页的侧栏和双栏布局">
</details>

## 准备

- **树莓派 4B 或 5** 适合日常使用。建议用网线接主路由，装 64 位 Raspberry Pi OS Lite。Pi 5 要用 Bookworm（12）或更新的版本。
- **Zero 2 W** 也能用。小内存设备会自动减少同时探测的节点数，并给 Xray 设置内存软目标。板载 Wi-Fi 要收发同一份数据，速度容易受影响，有条件可以接 USB 网卡。
- 树莓派 3 和 64 位 x86 小主机也可以装。系统从 Raspberry Pi OS 11、Debian 11 或 Ubuntu 22.04 起，还要看机型支持哪个版本。详见[机型、系统和性能测试](docs/hardware.md)。

准备一个可用的节点或订阅。树莓派和要用它的设备应在同一个局域网里，树莓派自己的 IPv4 网关指向主路由。

## 安装

SSH 登录树莓派，运行下面的命令。

```sh
curl -fsSL https://raw.githubusercontent.com/PVQQ/QforPi/main/install.sh | sudo bash
```

首次安装完成后，记下显示的管理页地址和随机密码。这时代理还没打开。

如果树莓派连不上 GitHub，可以临时借用电脑上的代理。先在电脑的代理软件里打开「允许局域网连接」，再把下面的地址换成电脑的 IP 和端口。

```sh
export https_proxy=http://192.168.1.10:7890
curl -fsSL https://raw.githubusercontent.com/PVQQ/QforPi/main/install.sh | sudo bash -s -- --proxy "$https_proxy"
```

也可以下载仓库，在仓库目录里运行 `sudo bash install.sh`。首次安装仍要从 GitHub 下载 Xray 和规则，必要时同样加 `--proxy`。

只检查安装条件可运行 `sudo bash install.sh --check`。用管道安装时，把命令末尾的 `sudo bash` 换成 `sudo bash -s -- --check`。用 `--help` 查看其他选项。

## 使用

假设主路由是 `192.168.1.1`，树莓派是 `192.168.1.5`。

1. 在主路由的 DHCP 设置里，把 `192.168.1.5` 保留给树莓派。树莓派改了 IP，已经填好网关的设备就找不到它了。
2. 打开 `http://192.168.1.5:8866`，用安装时的密码登录。在「概览 → 快速入门」里点「导入节点」[添加订阅](docs/nodes.md#添加节点)，或到「节点」页导入单条分享链接。选一个节点，点「使用」。
3. 回到「概览」，打开「启用 QforPi」，等状态变成「运行中」。点「检测 Google」确认当前节点能完成 HTTPS 请求。
4. 先试一台手机或电脑。点「快速入门 → 连接设备」查看本机的网关和 DNS。把设备当前网络的 IPv4 改成手动，按下表填写。网段不同的，以「设备」页上的地址为准。

| 设备上的设置 | 示例 |
| --- | --- |
| IP 地址 | `192.168.1.20`，选一个未被占用、在 DHCP 分配范围外的地址 |
| 子网掩码或前缀长度 | `255.255.255.0` 或 `24` |
| 网关（苹果设备上叫「路由器」） | `192.168.1.5` |
| DNS | 只填 `192.168.1.5` |

打开几个网站，在「设备」页就能看到这台设备的网速和流量。想确认 IPv6 路径，可以点「检查 IPv6 与 DNS」。详见[各系统设置](docs/clients.md)和[让全家设备自动使用树莓派](docs/clients.md#不想一台一台改)。

## 管理页常用操作

- 在「概览」看近期设备的总下载和上传速度，点「更换」切换节点，或点「查看设备」找到流量最大的设备。「网络状态」下方可以重新打开「快速入门」。
- 想知道某个域名会不会走代理，先用[网络 → 分流预览](docs/routing.md#分流预览)。想看实际出口和解析路径，打开[系统 → 诊断](docs/troubleshooting.md#检查出口和-dns)。
- 「概览」和「网络」共用底部的「撤销」和「应用」。代理已启用时调整分流、DNS 等设置，若出现倒计时，请先验证设备能上网，再于 **90 秒内**点「确认保留」。超时会恢复原设置。[哪些改动有保护](docs/routing.md#应用和恢复设置)

## 暂停和恢复

在管理页关掉「启用 QforPi」，设备仍通过树莓派上网，改走直连。代理启动失败时，默认也会暂时直连。节点连不上时，可以[自动换节点](docs/nodes.md#节点断了自动换)。如果不希望代理出错时直连，先了解[断网选项和限制](docs/routing.md#不想直连的话)。

**树莓派关机或断线会中断这些设备的 IPv4 连接。** 手动设置过的设备，把 IP 和 DNS 都改回自动即可恢复。全家都用树莓派时，要先[恢复主路由的 DHCP 设置](docs/clients.md#恢复主路由分配)。

## 升级和卸载

在「系统」页检查更新，QforPi 和 Xray 可以分别升级。重新运行安装命令也能升级，设置会保留。如果升级前代理正在运行，安装脚本会等管理页和代理都恢复，再删除旧版本。新版本启动失败或代理迟迟没恢复，脚本会尝试换回旧版本。

升级到 v0.6.0 后刷新已打开的管理页。升级保留原来的「局域网 IPv6」和[代理域名解析](docs/routing.md#代理域名解析)策略。旧配置缺少解析策略时默认用「自动」。

在「系统 → 备份」里可以下载或恢复设置。备份包含订阅地址和节点密钥，没有加密，不含管理密码、浏览器偏好或倒计时期间尚未确认的设置。请妥善保管。恢复后检查代理和 DHCP 状态。

卸载前，先让设备重新使用主路由的网关和 DNS。下面的命令按需单独运行。

| 用途 | 在树莓派上运行 |
| --- | --- |
| 查看运行状态和管理页地址 | `sudo qforpi status` |
| 重设管理密码 | `sudo qforpi passwd` |
| 管理页打不开时关掉代理、恢复直连 | `sudo qforpi direct` |
| 换管理页端口 | `sudo bash /opt/qforpi/install.sh --port 9000` |
| 卸载，保留配置 | `sudo bash /opt/qforpi/install.sh --uninstall` |
| 卸载并删除配置 | `sudo bash /opt/qforpi/install.sh --uninstall --purge` |

## 安全

管理页用 HTTP，密码和设置在传输时没有加密。只在可信的局域网里使用，不要把管理端口映射到公网。

## 其他文档

- [手机和电脑怎么设置](docs/clients.md)
- [节点和订阅](docs/nodes.md)
- [分流、DNS 和 IPv6](docs/routing.md)
- [选哪台树莓派和怎么测速](docs/hardware.md)
- [遇到问题](docs/troubleshooting.md)
- [代码和测试](docs/development.md)

管理页和一部分分流逻辑来自 [Q Lite](https://github.com/PVQQ/QLite)。许可证是 [GPL-3.0](LICENSE)，用到的其他项目见 [NOTICE](NOTICE)。
