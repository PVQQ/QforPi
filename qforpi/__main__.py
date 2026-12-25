"""The command qforpi."""
import getpass
import os
import signal
import sys
import threading

# No more than this. The commands that lift a block should work even if the rest is broken.
from . import HOME, RUN, VERSION, Failure, system

USAGE = '''用法：
  qforpi passwd            设置新的管理密码
  qforpi passwd --random   生成一个随机密码
  qforpi status            查看运行状态
  qforpi direct            关闭代理，让设备直连上网（管理页打不开时用）
  qforpi version           查看版本
'''


def options():
    """Port and device from /etc/qforpi/qforpi.conf."""
    found = {'PORT': '8866', 'IFACE': ''}
    for line in system.read(HOME + '/qforpi.conf').splitlines():
        key, equals, value = line.partition('=')
        if equals and key.strip() in found:
            found[key.strip()] = value.strip().strip('"\'')
    port = int(found['PORT']) if found['PORT'].isdigit() else 8866
    return port if 0 < port < 65536 else 8866, found['IFACE']


def serve():
    from . import web
    from .api import Api
    from .service import Service, first_start_since_boot
    from .store import Store
    os.umask(0o077)
    port, dev = options()
    store = Store()
    state = store.read()
    if first_start_since_boot() and state.enabled and not state.settings['boot']:
        state.enabled = False
        store.save(state)
    service = Service(store, port, dev)
    server = web.Server(port, Api(service), web.Auth())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    system.on_signals({signal.SIGHUP: server.auth.load, signal.SIGTERM: service.close, signal.SIGINT: service.close})
    service.run()
    server.shutdown()


def passwd(args):
    from . import web
    if '--random' in args:
        password = web.new_password()
        web.Auth().set(password)
        print(password)
    else:
        password = getpass.getpass('新密码（至少 8 个字符）：') if sys.stdin.isatty() else sys.stdin.readline().rstrip('\n')
        if sys.stdin.isatty() and getpass.getpass('再输入一次：') != password:
            sys.exit('两次输入不一致')
        try:
            web.Auth().set(password)
        except Failure as e:
            sys.exit('密码需要 8 到 128 个字符' if e.key == 'shortPassword' else '密码保存不了，请检查存储卡是不是满了或者坏了')
        print('已更新')
    # The running service reads the file again.
    system.run('systemctl', 'kill', '-s', 'HUP', '--kill-who=main', 'qforpi.service')


def main():
    command, args = (sys.argv[1:2] or [''])[0], sys.argv[2:]
    if command == 'version':
        print(VERSION)
        return
    if command not in ('serve', 'cleanup', 'passwd', 'status', 'direct', 'selftest'):
        sys.exit(USAGE)
    if os.geteuid():
        sys.exit('请用 sudo 运行')
    if command == 'selftest':
        from . import RULES, XRAY, updates
        sys.exit(updates.self_test(XRAY, RULES) or 0)
    if command == 'serve':
        serve()
    elif command == 'cleanup':
        os.makedirs(RUN, exist_ok=True)
        if '--all' in args:
            system.clean_up(everything=True)
        else:
            system.after_service(os.environ.get('SERVICE_RESULT', ''))
            print('done')       # for cleanup.sh
    elif command == 'passwd':
        passwd(args)
    elif command == 'direct':
        from . import direct
        os.makedirs(RUN, exist_ok=True)
        sys.exit(direct.lift(*options()))
    else:
        running = system.run('systemctl', 'is-active', 'qforpi.service')[0]
        net, port = system.find_net(options()[1])[0], options()[0]
        print('服务：%s' % ('运行中' if running else '未运行'))
        state = running and system.read(RUN + '/status') or 'off'
        print('代理：%s' % {'running': '运行中', 'off': '未启用'}.get(state, state))
        print('管理页：http://%s:%d' % (net.addr if net else '树莓派的IP', port))
        sys.exit(0 if running else 1)


if __name__ == '__main__':
    main()
