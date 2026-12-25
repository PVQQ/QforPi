# QPi

把树莓派变成旁路由。树莓派插到主路由上，在网页里配置好代理，手机和电脑仍连原来的 Wi-Fi，只要把网关改成树莓派的 IP，流量就会按规则走代理。

[安装](#安装) · [开始使用](#开始使用) · [设备设置](docs/clients.md) · [节点与订阅](docs/nodes.md) · [分流、DNS 与 IPv6](docs/routing.md) · [故障排查](docs/troubleshooting.md)

## 功能

- **不动主路由。** 哪台设备要用，就改哪台设备的网关，其他设备不受影响。
- **支持多种协议。** VLESS（REALITY、Vision、VLESS 加密）、VMess、Trojan、Shadowsocks（含 2022）、Hysteria2、WireGuard、SOCKS5、HTTP，也可以直接粘贴 Xray 出站 JSON。传输方式支持 RAW、XHTTP、WebSocket、gRPC、HTTPUpgrade 和 mKCP。
- **接管 IPv6。** 设备把 IPv4 网关指向树莓派后，它的 IPv6 也会自动改走树莓派，避免绕过代理。
- **分流。** 绕过大陆、全局、自定义三种模式。直连和代理列表可以填域名、IP 段、Geosite 和 GeoIP 分类。大陆流量由内核直接转发，不经过 Xray。
- **节点管理。** 多个订阅、节点测试、断线自动切换和切回、定时更新订阅和规则。
- **网页管理。** 有登录密码，能看到哪些设备正在使用，可以在网页里升级 QPi 和 Xray-core。

代理核心使用官方发布的 [Xray-core](https://github.com/XTLS/Xray-core)，安装时下载当时的最新正式版并校验 SHA-256。

## 系统要求

| 项目 | 要求 |
|---|---|
| 设备 | 树莓派 3、4、5、Zero 2 W 等，ARM64、ARMv7 或 ARMv6。也可以用 x86-64 小主机 |
| 系统 | Raspberry Pi OS 11 以上、Debian 11 以上、Ubuntu 22.04 以上 |
| 网络 | 和手机、电脑在同一个局域网。建议用网线连接主路由，用 Wi-Fi 也可以，但速度会低很多 |

## 安装

用 SSH 登录树莓派，运行这一条命令：

```sh
curl -fsSL https://raw.githubusercontent.com/PVQQ/QPi/main/install.sh | sudo bash
```

脚本会检查系统、安装需要的软件包、下载 Xray-core 和分流规则，完成后显示管理页地址和随机生成的管理密码。安装本身不会开启代理。

下载 GitHub 有困难时，可以借用局域网里已有的代理，例如电脑上开着「允许局域网连接」的客户端：

```sh
export https_proxy=http://192.168.1.10:7890
curl -fsSL https://raw.githubusercontent.com/PVQQ/QPi/main/install.sh | sudo bash -s -- --proxy "$https_proxy"
```

也可以把仓库下载到树莓派，在目录里运行 `sudo bash install.sh`。加上 `--help` 查看其他选项，加上 `--check` 只检查系统，不做改动。

## 开始使用

下面假设主路由是 `192.168.1.1`，树莓派是 `192.168.1.5`。

1. **固定树莓派的 IP。** 在主路由的 DHCP 设置里把 `192.168.1.5` 绑定给树莓派，避免以后变化。
2. **配置代理。** 用浏览器打开 `http://192.168.1.5:8866`，用安装时显示的密码登录。在 **节点** 页添加订阅或粘贴节点链接，点节点旁边的 **使用**，回到 **常规** 页打开 **启用 QPi**，等状态变成「运行中」。
3. **修改手机或电脑。** 保持原来的 Wi-Fi，把 IP 设置从自动改成手动：

| 设置 | 填写 |
|---|---|
| IP 地址 | `192.168.1.x`，选一个没人用的 |
| 子网掩码 | `255.255.255.0`，前缀长度 `24` |
| 网关 / 路由器 | `192.168.1.5` |
| DNS | `192.168.1.5` |

管理页的 **设备** 页会按你的网络显示应该填的值，也会列出正在使用的设备。各系统的具体位置见[设备设置](docs/clients.md)。

不想用时，把设备的 IP 设置改回自动即可。只关闭代理也可以，设备会经过树莓派直连上网。**树莓派关机或断线时，指向它的设备会断网**，改回自动就能恢复。

## 升级、备份与卸载

- **升级。** 在管理页打开 **系统 → 检查更新**，QPi 和 Xray-core 可以分别升级。重新运行安装命令也能升级，配置会保留。新版本没有正常启动时，会自动换回原来的版本。
- **换端口。** 运行 `sudo bash /opt/qpi/install.sh --port 9000`。
- **备份。** 配置都在 `/etc/qpi`，其中有订阅地址和节点密钥，请勿分享。
- **重设密码。** 运行 `sudo qpi passwd`。
- **卸载。** 运行 `sudo bash /opt/qpi/install.sh --uninstall`。配置会保留，加上 `--purge` 一起删除。卸载前先把设备改回自动。

## 安全

管理页只接受局域网访问，使用 HTTP，密码和配置在局域网内不加密传输。请只在自己信任的网络里使用，不要把端口映射到公网。

[开发与测试](docs/development.md) · [第三方组件与许可](NOTICE) · 许可证 [GPL-3.0](LICENSE)
