"""Measure repeated transfers in the network test lab on an idle Linux host."""
import argparse
import contextlib
import fcntl
import json
import math
import os
import sys
import time

import lab
import network


def cpu_time():
    with open('/proc/stat') as stat:
        ticks = [int(n) for n in stat.readline().split()[1:9]]
    return sum(ticks), ticks[3] + ticks[4]


def check_lab():
    if not __debug__:
        raise SystemExit('Assertions must be enabled.')
    if os.geteuid():
        raise SystemExit('Run on a disposable Linux test host as root.')
    for space in lab.SPACES:
        for parent in ('/run/netns', '/etc/netns'):
            path = parent + '/q-' + space
            if os.path.lexists(path):
                raise SystemExit('Existing test network: ' + path)


def samples(world, seconds, interval):
    world.use('vless reality vision')
    started = time.monotonic()
    while True:
        now = time.monotonic()
        total, idle = cpu_time()
        rate, h = network.transfer(world)
        after, rest = cpu_time()
        load = round(100 * (1 - (rest - idle) / (after - total)), 1) if after > total else None
        if world.panel.ok('state')['status'] != 'running':
            raise RuntimeError('Gateway stopped')
        yield {'elapsed_s': round(time.monotonic() - started, 2), 'hardware': h['hardware'],
               'http_mbit_s': round(rate, 1), 'qforpi_rss_bytes': h['self'], 'xray_rss_bytes': h['xray'],
               'cpu_percent': load, 'temperature_c': h['temperature'], 'undervoltage': h['undervoltage'],
               'throttled': h['throttled'], 'warnings': h['trouble'], 'previous_warnings': h['before']}
        if time.monotonic() - started >= seconds:
            return
        time.sleep(max(0, min(now + interval, started + seconds) - time.monotonic()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('xray', type=os.path.abspath)
    parser.add_argument('rules', type=os.path.abspath)
    parser.add_argument('--minutes', type=float, default=0, help='zero runs one sample')
    parser.add_argument('--interval', type=float, default=60, help='seconds between sample starts')
    args = parser.parse_args()
    if not math.isfinite(args.minutes) or args.minutes < 0 or not math.isfinite(args.interval) or args.interval < 1:
        parser.error('Use a nonnegative duration and an interval of at least one second.')
    check_lab()
    # Do not silently tear down a previous run. Keep stdout machine-readable.
    with open('/run/qforpi-soak.lock', 'a') as lock, contextlib.redirect_stdout(sys.stderr):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check_lab()
        world = None
        try:
            world = network.World(args.xray, args.rules)
            for sample in samples(world, args.minutes * 60, args.interval):
                print(json.dumps(sample, allow_nan=False), file=sys.__stdout__, flush=True)
        finally:
            if world:
                world.close()
            else:
                lab.destroy()
    if not all(network.results):
        raise SystemExit('Lab errors during the test.')


if __name__ == '__main__':
    main()
