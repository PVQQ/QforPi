#!/bin/bash
# Run inside the disposable Debian arm64 container from ci.yml. A container
# alone would always have the host's page size, so boot two real kernels.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive LC_ALL=C
test "$(uname -m)" = aarch64
apt-get update -qq
apt-get install -y -qq --no-install-recommends qemu-system-arm busybox-static cpio python3 util-linux >/dev/null

cd "$(mktemp -d)"
chmod 755 .
install -d -o _apt packages
mkdir -p root/{bin,dev,etc,proc,sys,tmp,run/qforpi}
cp -L /usr/bin/{python3,setpriv} /bin/busybox /t/xray root/bin
cp -r /src/{VERSION,qforpi,web} /t/rules root/
cp /src/tests/arm-guest.py root/
stdlib=$(python3 -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')
cp -a --parents "$stdlib" root/
ldd /usr/bin/{python3,setpriv} "$stdlib"/lib-dynload/*.so |
    awk '$2 == "=>" && $3 ~ /^\// {print $3} NF > 1 && $1 ~ /^\// {print $1}' |
    sort -u | xargs cp -L --parents -t root/
echo 'qforpi:x:900:900::/:/bin/false' >root/etc/passwd
echo 'qforpi:x:900:' >root/etc/group
cat >root/init <<'INIT'
#!/bin/busybox sh
export PATH=/bin
busybox mount -t devtmpfs devtmpfs /dev
exec </dev/console >/dev/console 2>&1
busybox mount -t proc proc /proc
busybox mount -t sysfs sysfs /sys
busybox ip link set lo up
python3 -B /arm-guest.py "$@" && echo QFORPI_GUEST_OK
busybox poweroff -f
INIT
chmod +x root/init
(cd root && find . -print0 | cpio --quiet --null -o -H newc) >initramfs

kernel() {
    local package
    package=$(apt-cache depends "linux-image-$1" | awk '/Depends: linux-image-[0-9]/ {print $2}')
    (cd packages && apt-get download "$package")
    dpkg-deb -x packages/"$package"_*.deb "$1"
}

boot() {
    local kernel=$1 ram=$2 pages=$3 width=$4
    timeout 360 qemu-system-aarch64 -machine virt,accel=tcg,gic-version=3 -cpu max -smp 4 -m "$ram" \
        -kernel "$kernel"/boot/vmlinuz-* -initrd initramfs -nic none -no-reboot \
        -display none -monitor none -serial stdio \
        -append "console=ttyAMA0 loglevel=4 panic=-1 rdinit=/init -- $ram $pages $width" | tee console
    grep -q '^QFORPI_GUEST_OK' console
}

kernel arm64
kernel arm64-16k
echo '| QEMU RAM (MiB) | Page (bytes) | Nodes | Probe listeners | GOMEMLIMIT | Xray RSS (MiB) |'
echo '| ---: | ---: | ---: | ---: | ---: | ---: |'
boot arm64 2048 4096 8
boot arm64-16k 2048 16384 8
boot arm64 512 4096 4
