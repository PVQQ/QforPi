"""What the user has saved: subscriptions, nodes, the chosen node and the settings."""
import copy
import hashlib
import json
import math
import os
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

from . import HOME, Failure, config, devices, nodes
from .files import write_file

MAX_GROUPS = 16
MAX_TOTAL = 512
RESERVED = {'manual', '手动', '手動', 'applied copy', '已应用副本', '已套用副本'}


class Trial:
    """An unconfirmed configuration never replaces the last working file.

    A restart, power loss or 'qforpi direct' will therefore use the old settings,
    even on a Pi without a working clock. Only an explicit confirmation writes.
    """
    def __init__(self, state):
        self.data = state.dump()
        self.id = secrets.token_hex(16)
        self.until = time.monotonic() + 90

    def remaining(self):
        return max(0, math.ceil(self.until - time.monotonic()))

    def summary(self):
        return {'id': self.id, 'seconds': self.remaining()}


class State:
    """A copy of the saved state. Change it, then save it."""

    def __init__(self, data=None, trial=None):
        data = data or {}
        self.trial = trial
        self.groups = data.get('groups') or []
        self.manual = data.get('manual') or []
        self.node = data.get('node') or {}
        self.settings = {**config.DEFAULTS, **{k: v for k, v in config.carry_over(data.get('settings') or {}).items() if k in config.DEFAULTS}}
        self.geo = data.get('geo') or ''
        self.pins = data.get('pins') or {}
        self.enabled = bool(data.get('enabled'))
        self.devices = data.get('devices') or {}
        self.dhcp = {'on': False, 'from': '', 'to': '', **(data.get('dhcp') or {})}

    def dump(self):
        return json.dumps({k: v for k, v in vars(self).items() if k != 'trial'}, ensure_ascii=False)

    def revision(self):
        return hashlib.sha256(json.dumps([self.enabled, self.geo, self.settings], sort_keys=True).encode()).hexdigest()

    def check_revision(self, request):
        if 'revision' in request and request['revision'] != self.revision():
            raise Failure('conflict')

    # Lookups

    def all(self):
        """All nodes in the order of the page."""
        return [n for g in self.groups for n in g['nodes']] + self.manual

    def group(self, gid):
        g = next((g for g in self.groups if g['id'] == gid), None)
        if not g:
            raise Failure('invalidGroup')
        return g

    def find(self, nid):
        """The node with this ID and whether it is a manual one. The applied node stays
        known after its subscription has dropped it."""
        for n in self.manual:
            if n['id'] == nid:
                return n, True
        for g in self.groups:
            for n in g['nodes']:
                if n['id'] == nid:
                    return n, False
        if nid and self.node.get('id') == nid:
            return self.node, False
        return None, False

    # Subscriptions

    def name_taken(self, name, skip=''):
        name = name.lower()
        return name in RESERVED or any(g['id'] != skip and g['name'].lower() == name for g in self.groups)

    def check_name(self, name, skip=''):
        if not 0 < len(name) <= 64 or '://' in name or not name.isprintable():
            raise Failure('invalidName')
        if self.name_taken(name, skip):
            raise Failure('groupExists')
        return name

    def default_name(self, url):
        base = (urlsplit(url).hostname or 'Subscription')[:59]
        name, i = base, 2
        while self.name_taken(name):
            name, i = '%s (%d)' % (base, i), i + 1
        return name

    def new_group(self, url, name=''):
        self.check_url(url)
        if len(self.groups) >= MAX_GROUPS:
            raise Failure('groupLimit')
        g = {'id': secrets.token_hex(8), 'name': self.check_name(name) if name else self.default_name(url),
             'url': url, 'updated': 0, 'nodes': []}
        self.groups.append(g)
        return g

    def check_url(self, url, skip=''):
        if not config.valid_url(url):
            raise Failure('url')
        if any(g['url'] == url and g['id'] != skip for g in self.groups):
            raise Failure('groupExists')

    def store_group(self, g, body, accepted=lambda n: True):
        """Save what a subscription returned. Return whether the chosen node changed,
        and why links were left out. accepted asks Xray about a node."""
        found, skipped = nodes.parse_all(body)
        if len(self.all()) - len(g['nodes']) + len(found) > MAX_TOTAL:
            raise Failure('groupLimit')
        # The same server can be in two subscriptions.
        for n in found:
            n['id'] = g['id'] + ':' + n['id']
        g['nodes'], g['updated'] = found, int(time.time())
        return self.follow(g, accepted), skipped

    def follow(self, g, accepted):
        """Move to the node that took the place of the chosen one: the only one with its
        name after an update. Never trade a node that works for one that cannot."""
        old = self.node
        if not old.get('id', '').startswith(g['id'] + ':'):
            return False
        for n in g['nodes']:
            if n['id'] == old['id']:
                old['name'] = n['name']
                return False
        same = [n for n in g['nodes'] if n['name'] == old['name']]
        if len(same) != 1 or not accepted(same[0]):
            return False
        self.choose(same[0])
        return True

    def delete_group(self, gid, live):
        g = self.group(gid)
        self.release(lambda nid: nid.startswith(gid + ':'), live)
        self.groups.remove(g)

    def release(self, match, live):
        """Forget the chosen node if it is one of those about to go, unless it is in use."""
        if live and match(live):
            raise Failure('inUse')
        if match(self.node.get('id', '')):
            if self.enabled:
                raise Failure('inUse')
            self.node, self.settings['selected'] = {}, ''

    # Nodes

    def choose(self, n):
        self.node, self.settings['selected'] = copy.deepcopy(n), n['id']

    def add_manual(self, found):
        """Add nodes that are new. Return how many."""
        known = {n['id'] for n in self.manual}
        fresh = [n for n in found if n['id'] not in known]
        if not fresh:
            raise Failure('duplicate')
        if len(self.all()) + len(fresh) > MAX_TOTAL or len(self.manual) + len(fresh) > nodes.MAX_NODES:
            raise Failure('groupLimit')
        self.manual.extend(fresh)
        return len(fresh)

    def save_node(self, nid, n, live):
        """Save an edited node. One from a subscription becomes a manual copy, which
        updates never overwrite. So does the applied one, until its successor is applied."""
        old, manual = self.find(nid) if nid else (None, False)
        if nid and not old:
            raise Failure('invalidNode')
        if any(m['id'] == n['id'] and m['id'] != nid for m in self.manual):
            raise Failure('duplicate')
        if manual and (nid == n['id'] or nid not in (self.node.get('id'), live)):
            self.manual[self.manual.index(old)] = n
        else:
            self.add_manual([n])
        if self.node.get('id') == n['id']:
            self.node['name'] = n['name']

    def delete_node(self, nid, live):
        n, manual = self.find(nid)
        if not manual:
            raise Failure('invalidNode')
        self.release(lambda i: i == nid, live)
        self.manual.remove(n)


def backup(state):
    """All that the user has set, for a file. The rules can be downloaded again."""
    return {k: v for k, v in vars(state).items() if k not in ('geo', 'trial')}


def from_backup(data):
    """Read a backup as carefully as everything else that comes from outside."""
    try:
        s = State({k: v for k, v in data.items() if k != 'geo'})
        s.settings = config.check(s.settings)
        if len(s.groups) > MAX_GROUPS or len(s.all()) > MAX_TOTAL:
            raise Failure('groupLimit')
        groups, s.groups = s.groups, []
        for old in groups:
            g = s.new_group(old['url'], str(old['name']))
            g['id'], g['updated'] = old['id'], int(old['updated'])
            if not re.fullmatch(r'[0-9a-f]{16}', g['id']) or len(old['nodes']) > nodes.MAX_NODES:
                raise ValueError
            g['nodes'] = [{**nodes.normalize(n), 'id': n['id']} for n in old['nodes']]
        s.manual = [{**nodes.normalize(n), 'id': n['id']} for n in s.manual]
        if s.node:
            s.node = {**nodes.normalize(s.node), 'id': s.node['id']}
        ids = [n['id'] for n in s.all()]
        if not all(isinstance(i, str) and re.fullmatch(r'[0-9a-f:]{8,80}', i) for i in ids + ([s.node['id']] if s.node else [])) or len(set(ids)) != len(ids):
            raise ValueError
        if not all(isinstance(k, str) and re.fullmatch(r'[0-9a-f]{64}', v) for k, v in s.pins.items()):
            raise ValueError
        s.settings['selected'] = s.node.get('id', '')
        s.enabled = s.enabled and bool(s.node)
        s.devices = devices.check(s.devices)
        s.dhcp = {'on': s.dhcp['on'] is True, 'from': str(s.dhcp['from']), 'to': str(s.dhcp['to'])}
    except (nodes.Skip, ValueError, TypeError, KeyError, AttributeError):
        raise Failure('badBackup') from None
    except Failure as e:
        raise Failure('badBackup', e.value) from None
    return s


class Store:
    """The state on disk. All changes go through the lock."""

    def __init__(self):
        self.path = HOME + '/state.json'
        self.lock = threading.RLock()
        self.broken = False
        self.data = '{}'
        self.trial = None
        self.shared = ('', None)
        try:
            with open(self.path, encoding='utf8') as f:
                self.data = f.read()
            State(json.loads(self.data))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError):
            self.data, self.broken = '{}', True

    def read(self, committed=False):
        trial = None if committed else self.trial
        return State(json.loads(trial.data if trial else self.data), trial)

    def look(self):
        """The same state for all who only look at it. The loop does so every few seconds,
        and hundreds of nodes take a small Pi a while to read."""
        cached, state = self.shared
        trial = self.trial
        data = trial.data if trial else self.data
        if data is not cached or state.trial is not trial:
            state = State(json.loads(data), trial)
            self.shared = data, state
        return state

    def stage(self, state):
        if self.broken:
            raise Failure('disk')
        if self.trial or state.trial:
            raise Failure('rollbackPending')
        self.trial = Trial(state)

    def resolve(self, token, confirm=False):
        trial = self.trial
        if not trial or trial.id != token or (confirm and not trial.remaining()):
            raise Failure('conflict')
        if confirm:
            write_file(self.path, trial.data)
            self.data = trial.data
        self.trial = None

    def save(self, state):
        if self.broken:
            # Never replace a file that might still be repaired.
            raise Failure('disk')
        self.put(state)

    def put(self, state):
        if self.trial or state.trial:
            raise Failure('rollbackPending')
        if self.broken:
            os.replace(self.path, self.path + '.broken')
            self.broken = False
        data = state.dump()
        write_file(self.path, data)
        self.data = data
