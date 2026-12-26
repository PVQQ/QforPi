# 代码和测试

[返回首页](../README.md) · [English](development.en.md)

QforPi 用 Python 3.9 及以上版本的标准库编写，无须编译。安装脚本把程序放在 `/opt/qforpi`，准备 Xray 和分流规则，安装 systemd 服务。配置保存在 `/etc/qforpi`。

## 从哪里读起

主循环在 `qforpi/service.py`。它对照已保存的设置和实际运行状态，只更新变化的部分。网络和防火墙变化会触发检查，平时每五秒读取一次设备列表，每分钟再做一次完整检查。

| 文件 | 职责 |
| --- | --- |
| `qforpi/nodes.py`、`qforpi/config.py` | 解析节点、校验设置、生成 Xray 出站和完整配置 |
| `qforpi/geo.py`、`qforpi/rules.py` | 读 GeoIP 和 Geosite 文件，生成 nftables 规则 |
| `qforpi/system.py`、`qforpi/netlink.py` | 处理网卡、内核参数、路由和防火墙，接收内核通知 |
| `qforpi/core.py`、`qforpi/failover.py` | 管理 Xray 进程，分批测试、切换和恢复节点 |
| `qforpi/fetch.py`、`qforpi/names.py` | 下载、DNS 查询、节点探测和节点域名解析 |
| `qforpi/ra.py` | 发送 IPv6 路由通告，检查设备回包和其他路由器通告的 DNS |
| `qforpi/dhcp.py`、`qforpi/devices.py` | 分配 IPv4 地址，管理设备规则和流量统计 |
| `qforpi/direct.py`、`qforpi/updates.py` | 命令行恢复直连，更新订阅、规则和程序 |
| `qforpi/journal.py`、`qforpi/health.py` | 记录事件和错误，读取 CPU、内存、温度和供电状态 |
| `qforpi/store.py`、`qforpi/files.py` | 保存设置，备份和恢复，写入文件 |
| `qforpi/api.py`、`qforpi/web.py`、`web/` | 管理页接口、登录、网页服务和前端 |

管理页文字集中在 `web/labels.tsv`，每行依次是键名、英文、简体中文和繁体中文，用制表符分隔。

### 双栈相关代码

`config.proxy_aaaa` 根据生效的 IPv6 模式、代理 DNS、`proxyAAAA` 和节点探测结果决定是否查询 AAAA。旧配置缺少该字段时使用 `auto`，保留原有的局域网 IPv6 模式。`fetch.has_ipv6` 通过节点并行查询两个 IPv6 目标，收到任一有效 TCP DNS 响应即可。服务会丢弃已经切换节点或进程后的旧结果，自动解析策略改变时可能重新加载 Xray。详见[解析策略](routing.md#代理域名解析)和[自动切换](nodes.md#节点断了自动换)。

## 测试

在仓库根目录运行单元测试和管理页测试。后者需要 Node.js，直接使用内置模块。

```sh
python3 -m unittest discover -s tests
node --check web/app.js
node tests/panel.js
bash -n install.sh
```

### 本机网络测试

`tests/network.py` 在 Linux 网络命名空间里搭建主路由、两台设备、树莓派网关、节点服务器、DNS 和网站。它发送真实数据包检查出口，覆盖节点协议、分流、DNS、IPv6、自动切换、故障断网和重启恢复。

**只在空闲的 Linux 测试机上运行。** 测试需要 root、网络命名空间、nftables 和 TPROXY 支持，会重建 `q-inet`、`q-router`、`q-pi`、`q-client`、`q-other`。不要与其他网络测试或正在使用的旁路由共用机器。保留 Python 断言，不要使用 `-O` 或 `PYTHONOPTIMIZE`。

1. 安装 Python 3、nftables、iproute2、iptables、radvd、udhcpc、OpenSSL、procps、ca-certificates 和 util-linux。
2. 准备对应架构的 Xray 可执行文件和包含 `geoip.dat`、`geosite.dat` 的规则目录。版本和下载方法见 [CI 配置](../.github/workflows/ci.yml)。
3. 如果还没有 `qforpi` 用户，运行 `sudo useradd --system qforpi`。确保这个用户能进入上级目录、执行 Xray、读取规则文件。

运行全套网络测试，或只运行第二条命令中的指定项目。

```sh
sudo python3 tests/network.py /path/to/xray /path/to/rules
sudo python3 tests/network.py /path/to/xray /path/to/rules split ipv6 dualstack
```

`dualstack` 覆盖三种代理域名解析策略、IPv6 DNS 上游、单个探测目标失效以及停用代理后的状态。内核没有 IPv6 时会跳过相关用例。单次 `throughput` 测试和重复采样的 `tests/soak.py` 共用同一套环境，命令和结果说明见[本机传输测试](hardware.md#本机传输测试)。

### 持续集成

GitHub Actions 在 ARM64 和 x86-64 上分别用 Debian 13 跑完整网络测试，在 x86-64 的 Debian 11、12 和 Ubuntu 22.04 上跑系统相关的子集。ARM64 还单独跑双栈和短时间重复传输测试。

容器和宿主机共用内核。为覆盖不同页大小，`tests/arm-pages.sh` 用 QEMU 启动 Debian 的 `linux-image-arm64` 和 `linux-image-arm64-16k`。`tests/arm-guest.py` 核对实际页大小和探测并发，用安装时的 Xray 运行用户加载规则，再启动双栈探测进程，等待每个节点的 3 个监听入口就绪。512 MiB 虚拟机检查 4 × 3 个入口，2 GiB 虚拟机检查 8 × 3 个入口。结果见 Actions 运行摘要。虚拟机不会模拟树莓派的网卡、供电和固件。

## 发布新版本

1. 将版本号写入 `VERSION`（如 `0.5.0`），在同一次变更中加入 `docs/releases/v0.5.0.md`，文件内包含中英文发布说明。合并前完成测试。
2. 推送到 `main` 后，CI 等单元测试和所有网络任务通过。只有本次推送改变了 `VERSION`、相应发布说明存在且非空，并且 `main` 的版本号仍与测试版本相同时，才会自动创建对应的标签和 GitHub Release。已有同名标签不会被覆盖。
3. 核对标签指向测试通过的提交。管理页检查更新仍读取 `main` 上的 `VERSION`，安装命令也从 `main` 下载。合并到主分支后，用户就可能看到更新。

首次安装优先尝试最新 Xray，不兼容时会尝试 `install.sh` 中的 `XRAY_TESTED` 版本。调整这个值之前，先用候选版本跑完整网络测试。
