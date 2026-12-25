"""What has happened, and what went wrong.

All of it stays in memory. The same error is kept once, with a count, and only goes to
the log of the system once an hour, because that log is on the card. No entry holds an
address or a name, so all of them can be shown to others."""
import collections
import contextlib
import errno
import os
import socket
import sys
import threading
import time
import traceback

from . import Failure

KINDS = 40          # different errors that are kept
AGAIN = 3600        # seconds until the same error is printed again
MOST = 30           # lines that are printed in that time


def describe(e):
    """One short word for an error. A mistake of our own comes with its place."""
    if isinstance(e, Failure):
        return e.key
    if isinstance(e, socket.timeout):
        return 'ETIMEDOUT'
    if isinstance(e, OSError):
        return errno.errorcode.get(e.errno, type(e).__name__)
    if not isinstance(e, BaseException):
        return str(e)
    place = [f for f in traceback.extract_tb(e.__traceback__) if '/qforpi/' in f.filename][-1:]
    return type(e).__name__ + ''.join(' at %s:%d' % (os.path.basename(f.filename), f.lineno) for f in place)


class Journal:
    def __init__(self):
        self.lock = threading.Lock()
        self.events = collections.deque(maxlen=40)
        self.errors = {}        # (where, what): [count, first, last]
        self.printed = {}       # the same: when
        self.lines = collections.deque(maxlen=MOST)

    def event(self, name, result='ok'):
        self.events.append((time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), name, result))

    def error(self, where, e):
        what, now = describe(e), time.monotonic()
        with self.lock:
            entry = self.errors.pop((where, what), None) or [0, time.time(), 0]
            entry[0] += 1
            entry[2] = time.time()
            # The latest one is always the last.
            self.errors[where, what] = entry
            for key in list(self.errors)[:-KINDS]:
                del self.errors[key]
            if now - self.printed.get((where, what), -AGAIN) < AGAIN or len(self.lines) == MOST and now - self.lines[0] < AGAIN:
                return
            self.printed = {k: v for k, v in self.printed.items() if now - v < AGAIN}
            self.printed[where, what] = now
            self.lines.append(now)
        times = ' (%d times)' % entry[0] if entry[0] > 1 else ''
        with contextlib.suppress(OSError, ValueError):
            print('error in %s: %s%s' % (where, what, times), file=sys.stderr, flush=True)

    def list(self):
        with self.lock:
            return [{'where': where, 'what': what, 'count': n, 'first': int(first), 'last': int(last)}
                    for (where, what), (n, first, last) in reversed(self.errors.items())]

    def clear(self):
        with self.lock:
            self.errors.clear()
