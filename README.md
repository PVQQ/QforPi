# QforPi

家里有闲着的树莓派，可以拿来当旁路由。把它接到主路由上，运行一条命令，再到网页里填好节点就能用。哪台手机或电脑想走代理，就把那台设备的网关和 DNS 改成树莓派的 IP，Wi-Fi 还连原来的。主路由不用动，其他设备也照常上网。

代理用的是官方的 [Xray-core](https://github.com/XTLS/Xray-core)，能连 VLESS（包括 REALITY）、VMess、Trojan、Shadowsocks、Hysteria2、WireGuard、SOCKS5 和 HTTP 节点。默认国内直连，国外走节点，也可以自己加规则，或者给某台设备单独指定。家里有 IPv6 的话会一起接管，不需要另外设置。

管理页是这个样子，手机和电脑都能打开。图里的节点和设备都是示例。

<p>
  <img src="docs/images/general.png" width="32%" alt="常规页：运行状态、流量分流和自动切换">
  <img src="docs/images/nodes.png" width="32%" alt="节点页：订阅里的节点和测试结果">
  <img src="docs/images/devices.png" width="32%" alt="设备页：每台设备的网速、流量和规则">
</p>

## 准备

家用旁路由推荐 **树莓派 4B 或 5**，用网线接主路由，装 64 位 Raspberry Pi OS Lite。Pi 5 要用 Bookworm（12）或更新的版本。

**Zero 2 W** 也能用，程序会给 Xray 设置内存软目标，自动切换节点时也会减少同时探测的节点数。用板载 Wi-Fi 时，同一份数据要收发两次，速度容易受影响。也可以接 USB 网卡。

树莓派 3 和 64 位 x86 小主机也可以装。软件的最低要求是 Raspberry Pi OS 11、Debian 11 或 Ubuntu 22.04，还要看机型支持哪个版本。详见[机型、系统和性能测试](docs/hardware.md)。

## 安装

SSH 登录树莓派，运行：

```sh
curl -fsSL https://raw.githubusercontent.com/PVQQ/QforPi/main/install.sh | sudo bash
```

装完会显示管理页的地址和一个随机密码，先记下来。这时代理还没打开，不会影响现在的网络。

如果树莓派连不上 GitHub，可以借电脑上的代理用一下。在电脑的代理软件里打开「允许局域网连接」，再把下面的地址换成电脑的 IP 和端口：

```sh
export https_proxy=http://192.168.1.10:7890
curl -fsSL https://raw.githubusercontent.com/PVQQ/QforPi/main/install.sh | sudo bash -s -- --proxy "$https_proxy"
```

也可以自己下载仓库，在目录里运行 `sudo bash install.sh`。Xray 和分流规则还是要从 GitHub 下载，连不上的话同样加 `--proxy`。

加 `--check` 会先看看系统能不能装，什么都不改；加 `--help` 能看到其他选项。

## 使用

假设主路由是 `192.168.1.1`，树莓派是 `192.168.1.5`。

先去主路由的 DHCP 设置里，把 `192.168.1.5` 固定给树莓派。不然哪天它换了 IP，改过网关的设备就都上不了网了。

然后用浏览器打开 `http://192.168.1.5:8866`，用刚才的密码登录。在「节点」页添加订阅，或者直接粘贴节点链接，挑一个点「使用」，再回到「常规」页打开「启用 QforPi」。等状态变成「运行中」，树莓派这边就好了。

最后改手机或电脑。打开当前 Wi-Fi 的设置，把 IP 从自动改成手动，照这样填：

| | |
|---|---|
| IP 地址 | `192.168.1.x`，挑一个没人用的 |
| 子网掩码 | `255.255.255.0`（要填前缀长度的话是 `24`） |
| 网关，苹果设备上叫「路由器」 | `192.168.1.5` |
| DNS | `192.168.1.5` |

不同系统在哪里改，[这里](docs/clients.md)有详细步骤。你家的网段如果不一样，管理页的「设备」页会显示该填什么。哪些设备在用、现在多快、今天用了多少流量，也在这一页看。

不想一台台改，可以[让全家都走树莓派](docs/clients.md#不想一台一台改)。

以后哪台设备不想用了，把它的 IP 设置改回自动就行。也可以在管理页关掉「启用 QforPi」，设备还是经过树莓派上网，只是全部直连。

代理万一跑不起来，QforPi 会先改成直连，免得全家断网。你要是宁可断网也不想直连，可以在「常规」页改掉，见[这里](docs/routing.md#不想直连的话)。

**树莓派关机或者断线的时候，改过网关的设备会跟着断网**，同样改回自动就能恢复。

## 升级和卸载

管理页的「系统」里可以检查更新，QforPi 和 Xray 分开升级。重新运行一遍安装命令也能升级，配置都会留着。如果升级前代理正在运行，安装脚本会等管理页和代理都恢复后才删除旧版本。新版本启动失败或代理迟迟没恢复，就会自动换回旧版本。

```sh
sudo qforpi passwd                               # 忘了密码，重新设一个
sudo qforpi direct                               # 管理页打不开时，关掉代理，让设备直连
sudo bash /opt/qforpi/install.sh --port 9000     # 换管理页的端口
sudo bash /opt/qforpi/install.sh --uninstall     # 卸载，保留配置
sudo bash /opt/qforpi/install.sh --uninstall --purge     # 卸载，配置也删掉
```

卸载前先把设备的 IP 设置改回自动。

在「系统」里可以下载备份。树莓派的存储卡坏了，换一张卡重新装好，再从备份恢复就行。备份里有订阅地址和节点密钥，不要发给别人。

## 安全

管理页只在局域网里能打开，走的是 HTTP，密码是明文传的。放在自己家里用没问题，不要把它的端口映射到公网，也不要在公共网络里开。

## 其他文档

- [手机和电脑怎么设置](docs/clients.md)
- [节点和订阅](docs/nodes.md)
- [分流、DNS 和 IPv6](docs/routing.md)
- [遇到问题](docs/troubleshooting.md)
- [代码和测试](docs/development.md)

管理页和一部分分流逻辑来自 [Q Lite](https://github.com/PVQQ/QLite)。许可证是 [GPL-3.0](LICENSE)，用到的其他项目写在 [NOTICE](NOTICE) 里。
