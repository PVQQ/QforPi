# 代码和测试

程序是用 Python 写的，只用标准库，没有要编译的东西。安装脚本做的事就是把仓库里的文件复制到 `/opt/qforpi`，再下载 Xray 和分流规则。

想改代码可以从 `qforpi/service.py` 看起，主循环在里面。它看正在跑的和保存的设置是不是一致，不一致就改过来。网络一有变化，内核会通知它；防火墙规则还在不在，每秒看一眼。都没有变化的话，每五秒只向内核读一次设备列表，每分钟再完整检查一遍，所以闲着的时候几乎不占 CPU。其他文件：

```
qforpi/nodes.py     解析节点，生成 Xray 出站
qforpi/config.py    生成完整的 Xray 配置
qforpi/geo.py       读 GeoIP 和 Geosite 文件
qforpi/rules.py     生成 nftables 规则
qforpi/system.py    网卡、内核参数、路由，写入规则
qforpi/netlink.py   直接向内核查询，接收变化通知
qforpi/failover.py  自动切换节点
qforpi/names.py     查节点域名的 IP
qforpi/ra.py        给设备发 IPv6 路由通告，检查有没有生效
qforpi/dhcp.py      分配 IP
qforpi/devices.py   单台设备的设置和流量统计
qforpi/core.py      启动 Xray，测试节点
qforpi/fetch.py     下载和 DNS 查询
qforpi/direct.py    管理页打不开时，用命令恢复直连
qforpi/updates.py   更新订阅、规则和程序
qforpi/journal.py   事件和错误记录
qforpi/health.py    CPU、内存、温度和供电
qforpi/store.py     保存配置，备份和恢复
qforpi/api.py       管理页的接口
qforpi/web.py       登录和网页服务
web/                管理页
```

管理页的文字都在 `web/labels.tsv`，每行依次是名称、英文、简体、繁体。

## 测试

单元测试直接运行：

```sh
python3 -m unittest discover -s tests
```

`tests/network.py` 会在本机用网络命名空间搭一个小网络，里面有主路由、两台设备、节点服务器、DNS 和网站，然后真的发数据包过去，看它们从哪里出来。各种协议、分流、IPv6、自动切换、代理出错时断网，还有程序崩溃以后能不能恢复，都会测到。要用 root 运行，先装好 nftables、iptables、radvd、udhcpc、OpenSSL 和 procps，再准备好 Xray。Xray 会用 `qforpi` 这个用户运行，所以不要放在别人读不到的目录里：

```sh
sudo useradd --system qforpi
sudo python3 tests/network.py /path/to/xray /path/to/rules
```

`rules` 目录里放 `geoip.dat` 和 `geosite.dat`。全部跑完要十几分钟，只想测一部分就在后面加名字，比如 `split ipv6`。

GitHub Actions 在 ARM64 和 x86-64 上分别用 Debian 13 跑全套测试，在 x86-64 上用 Debian 11、12 和 Ubuntu 22.04 跑跟系统有关的那几项。`throughput` 单独测一条 VLESS + REALITY + Vision 连接，方法见[机型和性能测试](hardware.md)。

Docker 和宿主机共用内核，换容器改不了页大小。`tests/arm-pages.sh` 在 ARM64 上用 QEMU 分别启动 Debian 的 `linux-image-arm64` 和 `linux-image-arm64-16k`。`tests/arm-guest.py` 核对实际页大小和探测并发，用安装时的 Xray 运行用户加载分流规则，再启动探测进程并等待所有套接字就绪。结果在 Actions 运行摘要里。这个测试不模拟树莓派的网卡、供电或固件。

## 发布新版本

改 `VERSION`，合并到 `main` 就行。用户检查更新时看的是 `main` 上的 `VERSION`，安装脚本也是从 `main` 下载的，所以不要把没测过的东西放进去。

安装时会下载最新的 Xray。如果最新版不兼容，会退回到 `install.sh` 里 `XRAY_TESTED` 写的版本，改这个值之前先用新版 Xray 把网络测试跑一遍。
