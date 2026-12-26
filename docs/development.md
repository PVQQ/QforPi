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
| `qforpi/diagnostics.py`、`qforpi/preview.py` | 检查出口和 DNS 路径，用本地规则预览分流 |
| `qforpi/store.py`、`qforpi/files.py` | 保存设置，备份和恢复，写入文件 |
| `qforpi/api.py`、`qforpi/web.py`、`web/` | 管理页接口、登录、网页服务和前端 |

管理页文字集中在 `web/labels.tsv`，每行依次是键名、英文、简体中文和繁体中文，用制表符分隔。

### 管理页与配置

管理页取得 `optionsRevision`，在 `apply`、`start`、`geo` 和 `resetGeo` 请求中作为 `revision` 发回。旧客户端可省略这个字段。版本不符时，服务端返回 `conflict`，客户端需刷新后再提交。

管理页在 `apply` 和 `start` 请求中传入 `guard: true`。代理已启用时（包括启动中或等待路由），影响当前网络的配置先在内存中试用 90 秒。状态里的 `rollback` 包含 `id` 和剩余秒数 `seconds`，平时为 `null`。带上同一个 `id` 调用 `confirmSettings` 保存或 `revertSettings` 恢复。首次启用、手动切换节点和 DHCP 均不在保护范围内。详见[应用和恢复设置](routing.md#应用和恢复设置)。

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

`tests/panel.js` 用模拟的页面和请求测试延迟响应、失联、结果过期、草稿冲突和设置确认。

### 浏览器测试和截图

在开发机的仓库根目录运行。树莓派安装 QforPi 时无须安装浏览器或 Playwright。

```sh
python3 -m venv build/venv
. build/venv/bin/activate
python -m pip install playwright==1.56.0
python -m playwright install --with-deps chromium webkit
python tests/browser.py chromium
python tests/browser.py webkit
```

两个浏览器都加载仓库中的管理页，使用本地模拟数据，在宽度 320 至 1360 像素的手机、平板和桌面布局下检查简体中文、繁体中文、英文和明暗主题。测试覆盖首次配置向导、节点批量检测和筛选、设备搜索、分流预览、配置确认与恢复，以及同意和取消出口检测。脚本会检查页面报错、横向溢出和访问本地测试服务以外的请求。

生成首页中英文示例截图前，先安装 Noto Sans CJK（Debian 和 Ubuntu 的包名是 `fonts-noto-cjk`），再运行以下命令。截图使用模拟数据，不代表树莓派实测。

```sh
python tests/browser.py chromium --screenshots build/screens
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
sudo python3 tests/network.py /path/to/xray /path/to/rules panel split ipv6 dualstack
```

`panel` 通过客户端实际访问网站，核对设置试用、恢复和确认后的分流，还检查备份内容、过期提交和重启恢复。

`dualstack` 覆盖三种代理域名解析策略、IPv6 DNS 上游、单个探测目标失效以及停用代理后的状态。内核没有 IPv6 时会跳过相关用例。单次 `throughput` 测试和重复采样的 `tests/soak.py` 共用同一套环境，命令和结果说明见[本机传输测试](hardware.md#本机传输测试)。

### 持续集成

GitHub Actions 在 ARM64 和 x86-64 上分别用 Debian 13 跑完整网络测试，在 x86-64 的 Debian 11、12 和 Ubuntu 22.04 上跑系统相关的子集。ARM64 还单独跑双栈和短时间重复传输测试。

容器和宿主机共用内核。为覆盖不同页大小，`tests/arm-pages.sh` 用 QEMU 启动 Debian 的 `linux-image-arm64` 和 `linux-image-arm64-16k`。`tests/arm-guest.py` 核对实际页大小和探测并发，用安装时的 Xray 运行用户加载规则，再启动双栈探测进程，等待每个节点的 3 个监听入口就绪。512 MiB 虚拟机检查 4 × 3 个入口，2 GiB 虚拟机检查 8 × 3 个入口。虚拟机还会加载管理页，用本地 GEO 规则检查 IP 分流预览。结果见 Actions 运行摘要。虚拟机不会模拟树莓派的网卡、供电和固件。

## 发布新版本

1. 将版本号写入 `VERSION`（如 `0.6.0`），在同一次变更中加入 `docs/releases/v0.6.0.md`，文件内包含中英文发布说明。合并前完成测试。
2. 推送到 `main` 后，CI 等待单元测试、管理页测试、两个浏览器和所有网络任务通过。只有本次推送改变了 `VERSION`、相应发布说明存在且非空，并且 `main` 的版本号仍与测试版本相同时，才会自动创建对应的标签和 GitHub Release。已有同名标签不会被覆盖。
3. 核对标签指向测试通过的提交。管理页检查更新仍读取 `main` 上的 `VERSION`，安装命令也从 `main` 下载。合并到主分支后，用户就可能看到更新。

首次安装优先尝试最新 Xray，不兼容时会尝试 `install.sh` 中的 `XRAY_TESTED` 版本。调整这个值之前，先用候选版本跑完整网络测试。
