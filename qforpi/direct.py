"""The command qforpi direct: a way out while the page does not open.

It has to work when other things do not, so it needs as little as possible, and says
nothing that it has not seen."""
import contextlib
import os
import time

from . import HOME, RUN, system

UNIT = 'qforpi.service'
# The exit codes, which the shell script around this command knows. Python itself returns 0
# for a program file that was cut off, and has done nothing then.
GONE_WRONG, WORKED = 3, 4


def lift(port, dev):
    """Turn the proxy off, like the page does. If the service does not come back, make this
    Pi a plain gateway without it. Return the exit code."""
    print('请稍等，最多一分钟…', flush=True)
    system.run('systemctl', 'stop', UNIT, timeout=60)
    trouble, gave, gives, dns = turn_off()
    for path in (system.STRICT, RUN + '/status'):
        with contextlib.suppress(OSError):
            os.unlink(path)
    system.clean_up()
    # A service that still finds the proxy turned on would block again.
    if not trouble and comes_back(dev):
        done = True
    else:
        trouble, gives = trouble or 'service', False
        system.run('systemctl', 'stop', UNIT, timeout=60)
        system.clean_up()
        done = plain_gateway(port, dev, dns)
    net, why = system.find_net(dev)
    if not net:
        done = False
        print('树莓派自己没有连上网络，设备现在还上不了网。请先%s，再运行一次这个命令。' % (
            '把树莓派自己的网关改成主路由的 IP' if why == 'ownGateway' else '检查它和路由器的连接'))
    elif not done:
        print('没有成功，设备可能还是上不了网。请把设备的 IP 设置改回自动，再重新运行一遍安装命令。')
    else:
        print({'': '已关闭代理，设备现在直连上网。要重新打开，到管理页启用 QforPi。',
               'service': '设备现在直连上网，但是 QforPi 启动不了。请重新运行一遍安装命令。',
               'program': '设备现在直连上网，但是 QforPi 的程序坏了。请重新运行一遍安装命令。',
               'disk': '设备现在直连上网，但是设置保存不了，QforPi 已经停掉。请检查存储卡是不是满了或者坏了。\n'
                       '树莓派重启以后，还会按原来的设置运行。'}[trouble])
    if gave and not gives:
        print('注意：树莓派已经不分配 IP 了。请马上到主路由里重新打开 DHCP，否则设备两小时内会断网。')
    return WORKED if done else GONE_WRONG


def turn_off():
    """Turn the proxy off in the settings. Return what went wrong with that, whether the Pi
    has handed out addresses, whether it goes on with that, and its DNS server."""
    # A service with a damaged file starts with new settings, and those do not hand out any.
    gave = False
    with contextlib.suppress(OSError), open(HOME + '/state.json', encoding='utf8', errors='replace') as f:
        gave = '"dhcp": {"on": true' in f.read()
    try:
        from .store import Store
        store = Store()
        state = store.read()
    except Exception:       # whatever is broken, go on
        return 'program', gave, False, '223.5.5.5'
    trouble = ''
    if state.enabled:
        state.enabled = False
        try:
            store.save(state)
        except Exception:
            trouble = 'disk'
    return trouble, gave, state.dhcp['on'], state.settings['local']


def comes_back(dev):
    # The service says that the proxy is off before it has set up anything. It always writes
    # a table of its own, unless there is no network.
    before = tables().get('qforpi_base') if system.find_net(dev)[0] else None
    system.run('systemctl', 'reset-failed', UNIT)
    if not system.run('systemctl', 'start', UNIT)[0]:
        return False
    for _ in range(60):
        time.sleep(0.5)
        if system.read(RUN + '/status') == 'off' and forwards() and tables().get('qforpi_base') != before:
            return True
    return False


def forwards():
    """Whether this Pi is a plain gateway now. Only what the kernel has counts, whatever the
    commands before this have said. Without the base table there is no DNS for the devices,
    and replies may go around the Pi."""
    found = tables()
    return system.read('/proc/sys/net/ipv4/ip_forward') == '1' and 'qforpi_base' in found and 'qforpi' not in found


def tables():
    """The tables of the firewall. None at all if the kernel does not tell, which counts as
    a failure above."""
    try:
        return system.tables()
    except OSError:
        return {}


def plain_gateway(port, dev, dns):
    net = system.find_net(dev)[0]
    if not net:
        return False
    from . import rules
    # Always, because those that are there may be for an address that the Pi no longer has.
    error = system.renew(rules.base(net, '' if system.answers_dns(net.addr) else dns))
    system.be_router(net)
    system.make_way(net, port)
    return not error and forwards()
