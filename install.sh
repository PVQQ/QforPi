#!/usr/bin/env bash
# QforPi：把树莓派变成旁路由。用法见 https://github.com/PVQQ/QforPi
# 大括号让 bash 读完整个脚本再执行，下载到一半的脚本不会运行。
{
set -euo pipefail
umask 022
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
PATH=/usr/sbin:/usr/bin:/sbin:/bin

REPO=PVQQ/QforPi
DIR=/opt/qforpi
CONF=/etc/qforpi
RULES=https://github.com/MetaCubeX/meta-rules-dat/releases/download/latest
XRAY=https://github.com/XTLS/Xray-core/releases
# 测试过的版本。查不到最新版，或最新版不兼容时使用。
XRAY_TESTED=26.12.22

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m注意：\033[0m%s\n' "$*" >&2; }
told=''
die() { printf '\033[1;31m安装失败：\033[0m%s\n' "$*" >&2; told=1; exit 1; }
report() { if [ -n "${QFORPI_STATUS:-}" ]; then echo "$1" >"$QFORPI_STATUS"; fi; }

usage() {
    cat <<'T'
用法：sudo bash install.sh [选项]

  --port 端口        管理页端口，默认 8866
  --iface 网卡       上网用的网卡，默认自动识别
  --proxy 地址       下载时使用的代理，例如 http://192.168.1.10:7890
  --mirror 地址      GitHub 加速地址，会加在下载链接前面
  --check            只检查系统是否支持，不做任何改动
  --uninstall        卸载，保留配置
  --uninstall --purge  卸载并删除配置
T
}

port='' iface='' mirror='' action=install clean='' purge=''
while [ $# -gt 0 ]; do
    case "$1" in
        --port|--iface|--proxy|--mirror|--clean) [ $# -ge 2 ] || { usage; exit 1; };;
    esac
    case "$1" in
        --port) port=$2; shift;;
        --iface) iface=$2; shift;;
        --proxy) export https_proxy=$2 http_proxy=$2; shift;;
        --mirror) mirror=${2%/}/; shift;;
        --clean) clean=$2; shift;;
        --check) action=check;;
        --upgrade) action=upgrade;;
        --uninstall) action=uninstall;;
        --purge) purge=1;;
        -h|--help) usage; exit 0;;
        *) usage; exit 1;;
    esac
    shift
done
case "$port" in *[!0-9]*) die "端口不对：$port";; esac
case "$iface" in *[!a-zA-Z0-9._-]*) die "网卡名不对：$iface";; esac
[ "$(id -u)" = 0 ] || die "需要 root 权限，请在命令前加 sudo"

if [ "$action" != check ]; then
    exec 9>/run/qforpi-install.lock
    flock -n 9 || die "另一个安装或升级正在进行，请等它完成"
fi

parts='qforpi web bin rules systemd VERSION LICENSE NOTICE install.sh'
swapping='' fresh='' had='' was_running=''
finish() {
    local code=$?
    trap '' HUP INT TERM
    trap - EXIT
    set +e
    if [ -n "$swapping" ]; then restore; fi
    rm -rf "$work" "$DIR/new" /run/qforpi/hold
    case "$clean" in /var/tmp/qforpi-upgrade-*) rm -rf "$clean";; esac
    if [ "$code" != 0 ]; then
        report upgradeFailed
        if [ -z "$told" ]; then warn "安装没有完成，请根据上面的提示处理后再运行一次"; fi
    fi
    exit "$code"
}
# --check 没有拿安装锁，不能清理别的安装进程正在用的文件。
if [ "$action" != check ]; then
    work=$(mktemp -d /var/tmp/qforpi-install.XXXXXX)
    trap finish EXIT
    trap 'exit 1' HUP INT TERM
fi

# 中途出错时，换回原来的程序和设置。
restore() {
    # 还没动过程序文件。old 可能是上次断电时留下的，不能拿来回滚。
    if [ "$swapping" = stopping ]; then
        systemctl start qforpi.service
        return
    fi
    if [ -n "$had" ]; then warn "正在换回原来的版本，请稍等"; fi
    # 平时先恢复直连。严格模式下继续等，直到原来的版本启动。
    if [ -n "$had" ] && [ -s /run/qforpi/strict ]; then touch /run/qforpi/hold; else rm -f /run/qforpi/hold; fi
    systemctl stop qforpi.service >/dev/null 2>&1
    rm -f /run/qforpi/status
    # 这个密码还没有显示过。
    if [ -n "$fresh" ]; then rm -f "$CONF/auth.json"; fi
    if [ -n "$had" ] && [ -d "$DIR/old/qforpi" ]; then
        for part in $parts; do
            if [ -e "$DIR/old/$part" ]; then rm -rf "${DIR:?}/$part"; mv "$DIR/old/$part" "$DIR/"; fi
        done
        rm -rf "$DIR/old"
        if [ -f "$work/qforpi.conf" ]; then cp "$work/qforpi.conf" "$CONF/qforpi.conf"; else rm -f "$CONF/qforpi.conf"; fi
        if [ -f "$DIR/systemd/qforpi.service" ]; then cp "$DIR/systemd/qforpi.service" /etc/systemd/system/qforpi.service; fi
        # 命令和程序要是同一个版本的，它们之间有约定的返回值。
        if [ -f "$work/command" ]; then cp "$work/command" /usr/local/bin/qforpi; fi
        systemctl daemon-reload
        port=${old_port:-8866}
        if systemctl restart qforpi.service && wait_for_service; then
            warn "已换回原来的版本和设置"
        else
            warn "旧版本也没能恢复运行，请检查 sudo qforpi status"
        fi
    elif [ -n "$had" ]; then
        systemctl restart qforpi.service >/dev/null 2>&1
    else
        # 第一次安装没有成功，不留下半成品。
        systemctl disable qforpi.service >/dev/null 2>&1
        nft delete table inet qforpi 2>/dev/null
        rm -rf "$DIR" /etc/systemd/system/qforpi.service /usr/local/bin/qforpi
        systemctl daemon-reload
    fi
}

# ------------------------------------------------------------------ 卸载

uninstall() {
    local dhcp=''
    if grep -q '"dhcp": {"on": true' "$CONF/state.json" 2>/dev/null; then dhcp=1; fi
    systemctl disable --now qforpi.service >/dev/null 2>&1 || true
    if [ -d "$DIR/qforpi" ]; then (cd "$DIR" && python3 -B -m qforpi cleanup --all) || true; fi
    # 程序坏了的时候，上面那步做不了。断网的规则不能留下。
    for table in qforpi qforpi_base; do nft delete table inet "$table" 2>/dev/null || true; done
    rm -f /etc/systemd/system/qforpi.service /usr/local/bin/qforpi
    systemctl daemon-reload
    rm -rf "$DIR" /run/qforpi /var/lib/qforpi
    if [ -n "$purge" ]; then rm -rf "$CONF"; fi
    userdel qforpi >/dev/null 2>&1 || true
    say "已卸载。请把手机和电脑的 IP 设置改回自动（DHCP）。"
    if [ -n "$dhcp" ]; then warn "之前由树莓派分配 IP。请马上到主路由里重新打开 DHCP，否则设备连不上网"; fi
    if [ -z "$purge" ] && [ -d "$CONF" ]; then say "配置保留在 $CONF，不需要时可以删除。"; fi
}
if [ "$action" = uninstall ]; then uninstall; exit 0; fi

# ------------------------------------------------------------------ 检查系统

ID='' ID_LIKE='' PRETTY_NAME=''
if [ -r /etc/os-release ]; then . /etc/os-release; fi
case " $ID $ID_LIKE " in
    *' debian '*|*' ubuntu '*|*' raspbian '*) ;;
    *) die "只支持 Raspberry Pi OS、Debian 和 Ubuntu，当前系统是 ${PRETTY_NAME:-未知}";;
esac
[ -d /run/systemd/system ] || die "系统没有使用 systemd"
case "$(uname -m)" in
    aarch64) asset=arm64-v8a;;
    armv7l) asset=arm32-v7a;;
    armv6l) asset=arm32-v6;;
    x86_64) asset=64;;
    *) die "不支持的处理器：$(uname -m)";;
esac
if [ "$(printf '%s\n5.4\n' "$(uname -r | cut -d- -f1)" | sort -V | head -n1)" != 5.4 ]; then
    die "内核版本太旧（$(uname -r)），至少需要 5.4。请先升级系统"
fi
say "系统：${PRETTY_NAME}，$(uname -m)，内核 $(uname -r)"

missing=()
for pair in python3:python3 nft:nftables ip:iproute2 curl:curl setpriv:util-linux; do
    command -v "${pair%%:*}" >/dev/null || missing+=("${pair##*:}")
done
[ -e /etc/ssl/certs/ca-certificates.crt ] || missing+=(ca-certificates)
if [ "$action" = check ]; then
    [ ${#missing[@]} = 0 ] || warn "还需要安装：${missing[*]}（正式安装时会自动装好）"
elif [ ${#missing[@]} -gt 0 ]; then
    say "安装需要的软件包：${missing[*]}"
    apt-get update -qq || warn "软件源更新失败，继续尝试安装"
    apt-get install -y -qq --no-install-recommends "${missing[@]}" >/dev/null || die "软件包安装失败，请检查网络和软件源"
fi
if command -v python3 >/dev/null; then
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || die "Python 版本太旧，至少需要 3.9。请先升级系统"
fi

# --check 只让内核校验规则，安装时才实际创建和删除测试表。
kernel_works() {
    local args=()
    if [ "$action" = check ]; then args=(-c); fi
    nft "${args[@]}" -f - 2>/dev/null <<'N' || return 1
table inet qforpi_try {
    set s { type ether_addr . ipv4_addr; flags dynamic,timeout; timeout 1s; }
    chain a { type filter hook prerouting priority mangle; iifname "qforpi-none" fib daddr type local meta l4proto tcp tproxy ip to 127.0.0.1:1 accept; }
    chain b { type nat hook postrouting priority srcnat; oifname "qforpi-none" masquerade; }
    chain c { type nat hook prerouting priority dstnat; iifname "qforpi-none" udp dport 53 dnat ip to 127.0.0.1:1; }
    chain d { type filter hook forward priority filter; iifname "qforpi-none" ct mark 1 reject with icmpx type port-unreachable; }
}
N
    if [ "$action" != check ]; then nft delete table inet qforpi_try; fi
}
if command -v nft >/dev/null && ! kernel_works; then
    if [ "$action" != check ] && [ "$ID" = ubuntu ]; then
        say "内核缺少防火墙模块，尝试安装 linux-modules-extra"
        apt-get update -qq || true
        apt-get install -y -qq "linux-modules-extra-$(uname -r)" >/dev/null 2>&1 || true
        # 这个包会跟着内核一起升级。
        case "$(uname -r)" in *-raspi) apt-get install -y -qq linux-modules-extra-raspi >/dev/null 2>&1 || true;; esac
    fi
    kernel_works || die "内核缺少 nftables 或 TPROXY 模块。刚升级过系统的话，请重启树莓派后再运行一次"
fi
if systemctl is-active --quiet firewalld 2>/dev/null; then
    warn "检测到 firewalld，它会拦截设备的流量。请先停用：sudo systemctl disable --now firewalld"
fi
# 端口被别的程序占用时，先说清楚，不要等到换完程序。
old_port=$(sed -n 's/^PORT=//p' "$CONF/qforpi.conf" 2>/dev/null || true)
port=${port:-${old_port:-8866}}
if [ "$port" -lt 1 ] || [ "$port" -gt 65535 ]; then die "端口不对：$port"; fi
is_ours() { curl -fsSI --noproxy '*' --max-time 3 "http://127.0.0.1:$port/" 2>/dev/null | grep -qi '^server: qforpi'; }
# 管理页比网关先启动。升级前在用代理的，等新进程连续三次报告运行中。
wait_for_service() {
    local tries=60 good=0
    if [ -n "$was_running" ]; then tries=120; fi
    while [ "$tries" -gt 0 ]; do
        if is_ours && { [ -z "$was_running" ] || grep -qx running /run/qforpi/status 2>/dev/null; }; then
            good=$((good + 1))
            if [ -z "$was_running" ] || [ "$good" -ge 3 ]; then return 0; fi
        else
            good=0
        fi
        tries=$((tries - 1))
        sleep 1
    done
    return 1
}
if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null && ! is_ours; then
    die "端口 $port 已被其他程序占用，请加上 --port 换一个，例如 --port 9000"
fi
if [ "$action" = check ]; then say "检查通过，可以安装。"; exit 0; fi

# ------------------------------------------------------------------ 下载

get() { curl -fsSL --retry 3 --retry-delay 2 --connect-timeout 15 -o "$2" "$mirror$1"; }
sum_of() { sha256sum "$1" | cut -d' ' -f1; }

here=$(cd "$(dirname "${BASH_SOURCE[0]:-/nonexistent}")" 2>/dev/null && pwd || true)
if [ -n "$here" ] && [ -f "$here/qforpi/__main__.py" ] && [ -f "$here/VERSION" ]; then
    source=$here
else
    say "下载 QforPi"
    get "https://codeload.github.com/$REPO/tar.gz/refs/heads/main" "$work/qforpi.tgz" ||
        die "无法从 GitHub 下载。可以用 --proxy 指定代理，或用 --mirror 指定加速地址"
    mkdir "$work/source"
    tar xzf "$work/qforpi.tgz" -C "$work/source" --strip-components 1
    source=$work/source
fi
version=$(cat "$source/VERSION")
# 升级，或用已安装的程序改设置时，规则和 Xray 能用就不重新下载。
keep=''
if [ "$action" = upgrade ] || [ "$source" = "$DIR" ]; then keep=1; fi

mkdir "$work/rules"
fetch_rules() {
    local pair name file
    for pair in geoip.dat:geoip-lite.dat geosite.dat:geosite.dat; do
        name=${pair%%:*} file=${pair##*:}
        get "$RULES/$file" "$work/rules/$name" && get "$RULES/$file.sha256sum" "$work/sum" || return 1
        [ "$(sum_of "$work/rules/$name")" = "$(cut -d' ' -f1 "$work/sum")" ] || { warn "规则校验失败"; return 1; }
    done
}
if [ -z "$keep" ] || [ ! -s "$DIR/rules/geosite.dat" ]; then
    say "下载分流规则"
    if ! fetch_rules; then
        [ -s "$DIR/rules/geosite.dat" ] || die "分流规则下载失败"
        warn "分流规则下载失败，沿用原来的规则"
        rm -rf "$work/rules"
        cp -r "$DIR/rules" "$work/rules"
    fi
else
    rm -rf "$work/rules"
    cp -r "$DIR/rules" "$work/rules"
fi

if ! id qforpi >/dev/null 2>&1; then useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin qforpi; fi
# 让这个版本的 QforPi 试一遍 Xray 是否接受它写的配置。
suits() { (chmod 755 "$work" && cd "$source" && QFORPI_XRAY=$1 QFORPI_RULES=$work/rules python3 -B -m qforpi selftest) 2>"$work/why"; }

# 成功时把程序放在 $work/xray。
fetch_xray() {
    local tag=$1 want
    get "$XRAY/download/v$tag/Xray-linux-$asset.zip.dgst" "$work/dgst" || { warn "Xray v$tag 下载失败"; return 1; }
    want=$(sed -n 's/^SHA2-256= *\([0-9a-f]\{64\}\)[[:space:]]*$/\1/p' "$work/dgst")
    [ -n "$want" ] || { warn "Xray v$tag 没有校验值"; return 1; }
    get "$XRAY/download/v$tag/Xray-linux-$asset.zip" "$work/xray.zip" || { warn "Xray v$tag 下载失败"; return 1; }
    [ "$(sum_of "$work/xray.zip")" = "$want" ] || { warn "Xray 校验失败"; return 1; }
    python3 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extract("xray", sys.argv[2])' "$work/xray.zip" "$work" || return 1
    chmod 755 "$work/xray"
    suits "$work/xray" || { warn "Xray v$tag 不适用于这个版本的 QforPi：$(tail -n1 "$work/why")"; rm -f "$work/xray"; return 1; }
}
have=$("$DIR/bin/xray" version 2>/dev/null | awk 'NR == 1 {print $2}' || true)
if [ -n "$keep" ] && [ -n "$have" ] && suits "$DIR/bin/xray"; then
    say "沿用 Xray-core v$have"
else
    # 下载地址的跳转里带有最新的版本号，不受 GitHub API 次数限制。
    latest=$(curl -fsSI --connect-timeout 15 "$mirror$XRAY/latest/download/Xray-linux-$asset.zip.dgst" 2>/dev/null |
        sed -n 's#^[Ll]ocation:.*/download/v\([0-9.]*\)/.*#\1#p' | tr -d '\r' | head -n1 || true)
    [ -n "$latest" ] || warn "查不到 Xray 的最新版本"
    # 已装的版本不比查到的旧，或者查不到时，继续使用。
    if [ -n "$have" ] && [ "$(printf '%s\n%s\n' "$have" "$latest" | sort -V | tail -n1)" = "$have" ] && suits "$DIR/bin/xray"; then
        say "沿用 Xray-core v$have"
    else
        latest=${latest:-$XRAY_TESTED}
        say "下载 Xray-core v$latest"
        if ! fetch_xray "$latest"; then
            [ "$latest" != "$XRAY_TESTED" ] || die "没有装上 Xray-core，原因见上面的提示"
            warn "改用 v$XRAY_TESTED"
            fetch_xray "$XRAY_TESTED" || die "没有装上 Xray-core，原因见上面的提示"
        fi
    fi
fi

# ------------------------------------------------------------------ 安装

say "安装 QforPi v$version"
mkdir -p "$DIR" "$CONF"
chmod 700 "$CONF"
new=$DIR/new
rm -rf "$new"
mkdir "$new"
cp -r "$source/qforpi" "$source/web" "$source/systemd" "$new/"
cp "$source/VERSION" "$source/LICENSE" "$source/NOTICE" "$source/install.sh" "$new/"
find "$new" -name __pycache__ -prune -exec rm -rf {} +
mkdir "$new/bin" "$new/rules"
if [ -x "$work/xray" ]; then mv "$work/xray" "$new/bin/xray"; else cp -p "$DIR/bin/xray" "$new/bin/xray"; fi
cp "$work/rules/"* "$new/rules/"
if [ ! -s "$new/rules/geo.json" ]; then
    (cd "$new" && python3 -B -c '
from qforpi import updates
import json
files = {n: open("rules/" + n, "rb").read() for n in updates.FILES}
json.dump(updates.describe(files), open("rules/geo.json", "w"))') || die "分流规则无法读取"
fi
chown -R root:root "$new"
chmod -R u=rwX,go=rX "$new"

# 从这里到新版本启动，设备的流量会等待，不会直连。出错时由 restore 恢复。
if [ -f "$CONF/qforpi.conf" ]; then cp "$CONF/qforpi.conf" "$work/qforpi.conf"; fi
if [ -f /usr/local/bin/qforpi ]; then cp /usr/local/bin/qforpi "$work/command"; fi
active=inactive
if [ -d "$DIR/qforpi" ]; then
    had=1
    active=$(systemctl show --property=ActiveState --value qforpi.service) || die "无法查询原来的服务状态"
    [ -n "$active" ] || die "无法查询原来的服务状态"
fi
if [ "$active" != inactive ] && [ "$active" != failed ]; then
    # 旧服务可能正在重写状态文件。读不到时按正在运行处理。
    for _ in 1 2 3; do
        previous=$(cat /run/qforpi/status 2>/dev/null || true)
        if [ -n "$previous" ]; then break; fi
        sleep 0.1
    done
    if [ "$previous" = running ] || [ -z "$previous" ]; then was_running=1; fi
    swapping=stopping
fi
if [ -d /run/qforpi ]; then touch /run/qforpi/hold; fi
if ! systemctl stop qforpi.service >/dev/null 2>&1 && [ "$swapping" = stopping ]; then die "无法停止原来的服务"; fi
rm -f /run/qforpi/status
rm -rf "$DIR/old"
mkdir "$DIR/old"
swapping=1
for part in $parts; do
    if [ -e "$DIR/$part" ]; then mv "$DIR/$part" "$DIR/old/"; fi
    mv "$new/$part" "$DIR/"
done
rmdir "$new"
sync

set_option() {
    touch "$CONF/qforpi.conf"
    sed -i "/^$1=/d" "$CONF/qforpi.conf"
    if [ -n "$2" ]; then echo "$1=$2" >>"$CONF/qforpi.conf"; fi
}
set_option PORT "$port"
if [ -n "$iface" ]; then set_option IFACE "$iface"; fi

cat >/usr/local/bin/qforpi <<'C'
#!/bin/sh
cd /opt/qforpi 2>/dev/null || { [ "$1" = direct ] && cd /; } || {
    echo '找不到 /opt/qforpi，请重新运行一遍安装命令。' >&2
    exit 1
}
[ "$1" = direct ] || exec python3 -B -m qforpi "$@"
python3 -B -m qforpi direct 2>/dev/null
# 4 是成功，3 是没成功。程序文件被截断时，Python 什么也不做就返回 0，所以 0 不算数。
case $? in
    4) exit 0 ;;
    3) exit 3 ;;
esac
# 程序坏了，也要能解除断网。
if [ "$(id -u)" != 0 ]; then echo '请用 sudo 运行' >&2; exit 1; fi
systemctl stop qforpi.service
rm -f /run/qforpi/strict
nft delete table inet qforpi 2>/dev/null
echo 1 >/proc/sys/net/ipv4/ip_forward
if [ -e /run/qforpi/shut ] && [ -e /proc/sys/net/ipv6 ]; then echo 1 >/proc/sys/net/ipv6/conf/all/forwarding; fi
# 以内核里实际的状态为准。
if nft list table inet qforpi_base >/dev/null 2>&1 && ! nft list table inet qforpi >/dev/null 2>&1 &&
    [ "$(cat /proc/sys/net/ipv4/ip_forward)" = 1 ]; then
    code=0
    echo '断网已经解除，但是 QforPi 的程序坏了。请重新运行一遍安装命令。'
else
    code=3
    echo '没有成功，设备可能还是上不了网。请把设备的 IP 设置改回自动，再重新运行一遍安装命令。'
fi
if grep -q '"dhcp": {"on": true' /etc/qforpi/state.json 2>/dev/null; then
    echo '注意：树莓派已经不分配 IP 了。请马上到主路由里重新打开 DHCP，否则设备两小时内会断网。'
fi
exit $code
C
chmod 755 /usr/local/bin/qforpi
cp "$DIR/systemd/qforpi.service" /etc/systemd/system/qforpi.service
chmod 644 /etc/systemd/system/qforpi.service
systemctl daemon-reload

password=''
if [ ! -s "$CONF/auth.json" ]; then fresh=1; password=$(/usr/local/bin/qforpi passwd --random); fi
systemctl enable --quiet qforpi.service
systemctl restart qforpi.service

if ! wait_for_service; then
    journalctl -u qforpi.service -n 15 --no-pager >&2 || true
    die "服务没有正常启动"
fi
swapping=''
rm -rf "$DIR/old" /run/qforpi/hold
report upgradeDone

address=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n1)
router=$(ip -4 route show default | sed -n 's/.* via \([0-9.]*\).*/\1/p' | head -n1)
address=${address:-树莓派的IP}
echo
say "安装完成"
echo
echo "  管理页    http://$address:$port"
if [ -n "$password" ]; then echo "  管理密码  $password"; else echo "  管理密码  沿用原来的（忘记时运行 sudo qforpi passwd）"; fi
echo
echo "接下来："
echo "  1. 在管理页添加订阅或节点，选好后打开「启用 QforPi」"
echo "  2. 在主路由里给树莓派固定 IP：$address"
echo "  3. 手机或电脑保持原来的 Wi-Fi，IP 设置改成手动："
echo "     网关和 DNS 都填 $address（原来是 ${router:-主路由的 IP}）"
exit 0
}
