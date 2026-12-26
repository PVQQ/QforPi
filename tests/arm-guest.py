"""PID 1's smoke test in the offline ARM64 guest built by arm-pages.sh."""
import os
import sys

from qforpi import RULES, config, core, health, nodes


def main(ram, page, width):
    board = health.hardware()
    assert board['machine'] == 'aarch64' and board['pageSize'] == page, board
    assert len(os.sched_getaffinity(0)) == 4
    assert core.probe_width() == width
    budget = core.thrift().get('GOMEMLIMIT')
    assert bool(budget) == (ram == 512)
    error = core.test(config.build_rules_test({'proxy': '', 'direct': ''}), RULES)
    assert not error, error
    items = [nodes.parse('trojan://test@example.com:443')] * width
    proxy = core.Core(lambda path: config.build_probe(items, path, ipv6=True), RULES)
    try:
        listeners = [i['tag'] for i in proxy.config['inbounds']]
        assert len(listeners) == width * (1 + len(config.V6_PROBES))
        proxy.wait(listeners, limit=90)
        rss = health.resident(proxy.process.pid)
        assert proxy.alive and rss > 0
        print('| %d | %d | %d | %d | %s | %.1f |' % (ram, page, width, len(listeners), budget or 'default', rss / 2**20))
    finally:
        proxy.stop()


if __name__ == '__main__':
    main(*map(int, sys.argv[1:]))
