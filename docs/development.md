# 开发与测试

[返回首页](../README.md)

QPi 只使用 Python 标准库，没有需要编译的部分。安装脚本把仓库里的文件复制到 `/opt/qpi`。

| 文件 | 内容 |
|---|---|
| `qpi/nodes.py` | 解析和检查节点，生成 Xray 出站 |
| `qpi/config.py` | 设置和 Xray 配置 |
| `qpi/geo.py` | 读取 GeoIP 和 Geosite |
| `qpi/system.py` | 网络检测、内核参数、nftables 规则 |
| `qpi/ra.py` | 单独发给设备的 IPv6 路由通告 |
| `qpi/service.py` | 主循环、启动和恢复、断线切换 |
| `qpi/core.py` | 以低权限用户运行 Xray，测试节点 |
| `qpi/updates.py` | 更新规则、订阅和程序 |
| `qpi/api.py`、`qpi/web.py` | 管理页的接口、登录和网页服务 |
| `web/` | 管理页。`labels.tsv` 每行依次是名称、英文、简体中文和繁体中文 |

## 测试

单元测试不需要网络：

```sh
python3 -m unittest discover -s tests
```

网络测试用网络命名空间搭建一个小型互联网，包括主路由、两台设备、节点服务器、DNS 和网站，让真实的数据包经过整套规则。它会逐个测试各种协议，也会测试分流、IPv6、断线切换和异常恢复。需要 root、nftables、radvd、OpenSSL 和 Xray：

```sh
sudo useradd --system qpi
sudo python3 tests/network.py /path/to/xray /path/to/rules
```

`/path/to/rules` 里放 `geoip.dat` 和 `geosite.dat`。在后面加上名称可以只运行一部分，例如 `split ipv6`。

## 发布

修改 `VERSION` 并合并到 `main`。管理页的检查更新读取 `main` 分支的 `VERSION`，安装脚本也从 `main` 下载，所以 `main` 应始终可用。升级 `install.sh` 里的 `XRAY_TESTED` 前，先用新版 Xray 运行一遍网络测试。
