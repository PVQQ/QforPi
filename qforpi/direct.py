"""The command qforpi direct: a way out while the page does not open.

It has to work when other things do not, so it needs as little as possible, and says
nothing that it has not seen."""
import contextlib
import os
import time

from . import RUN, system

UNIT = 'qforpi.service'
GONE_WRONG = 3      # The shell script around this command knows it.


def lift(port, dev):
    """Turn the proxy off, like the page does. If the service does not come back, make this
    Pi a plain gateway without it. Return the exit code."""
    print('请稍等，最多半分钟…', flush=True)
    system.run('systemctl', 'stop', UNIT, timeout=60)
    off, dhcp, dns = turn_off()
    for path in (system.STRICT, RUN + '/status'):
        with contextlib.suppress(OSError):
            os.unlink(path)
    system.clean_up()
    # A service that still finds the proxy turned on would block again.
    if off and comes_back():
        print('已关闭代理，设备现在直连上网。要重新打开，到管理页启用 QforPi。')
        return 0
    system.run('systemctl', 'stop', UNIT, timeout=60)
    system.clean_up()
    if not plain_gateway(port, dev, dns):
        print('没有成功。请把设备的 IP 设置改回自动，再重新运行一遍安装命令。')
        return GONE_WRONG
    if off:
        print('设备现在直连上网，但是 QforPi 启动不了。请重新运行一遍安装命令。')
    else:
        print('设备现在直连上网，但是设置保存不了，QforPi 已经停掉。请检查存储卡是不是满了或者坏了。\n'
              '树莓派重启以后，还会按原来的设置运行。')
    if dhcp:
        print('注意：树莓派已经不分配 IP 了。请马上到主路由里重新打开 DHCP，否则设备两小时内会断网。')
    return 0


def turn_off():
    """Return whether the proxy is off in the settings now, and what else is of use here."""
    try:
        from .store import Store
        store = Store()
        state = store.read()
    except Exception:       # whatever is broken, go on
        return False, False, '223.5.5.5'
    found = state.dhcp['on'], state.settings['local']
    if state.enabled:
        state.enabled = False
        try:
            store.save(state)
        except Exception:
            return False, *found
    return True, *found


def comes_back():
    system.run('systemctl', 'reset-failed', UNIT)
    if not system.run('systemctl', 'start', UNIT)[0]:
        return False
    for _ in range(60):
        time.sleep(0.5)
        if system.read(RUN + '/status') == 'off' and forwards():
            return True
    return False


def forwards():
    return system.read('/proc/sys/net/ipv4/ip_forward') == '1' and 'qforpi' not in system.tables()


def plain_gateway(port, dev, dns):
    net = system.find_net(dev)[0]
    if not net:
        return False
    if 'qforpi_base' not in system.tables():
        from . import rules
        system.replace('qforpi_base', rules.base(net, '' if system.answers_dns(net.addr) else dns))
    system.be_router(net)
    system.make_way(net, port)
    return forwards()
