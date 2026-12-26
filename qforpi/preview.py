"""Preview saved routing rules locally. Never resolve a user's test destination."""
import ipaddress
import mmap
import threading

from . import Failure, config, geo, nodes, service


def target(value):
    if isinstance(value, str) and 0 < len(value) <= 256 and '%' not in value:
        value = value.strip()
        try:
            return ipaddress.ip_address(value)
        except ValueError:
            pass
        try:
            domain = value.encode('idna').decode().lower()
            if domain.endswith('.'):
                domain = domain[:-1]
            if nodes.is_domain(domain) and not domain.replace('.', '').isdigit():
                return domain
        except UnicodeError:
            pass
    raise Failure('entry')


def site(entry, host, wanted):
    """Scan each group only once, even for several attribute filters.
    Do not execute regular expressions from downloaded files in Python."""
    found = dict.fromkeys(wanted, False)
    for field, item in geo.fields(entry):
        if field != 2:
            continue
        kind, word = 0, ''
        for number, value in geo.fields(item):
            if number == 1:
                kind = value
            elif number == 2:
                word = value.tobytes().decode().lower()
        if not word:
            continue
        if kind == 0 and word not in host:
            continue
        if kind == 2 and host != word and not host.endswith('.' + word):
            continue
        if kind == 3 and host != word:
            continue
        hit = True if kind in (0, 2, 3) else None
        attrs = {v.tobytes().decode() for number, attr in geo.fields(item) if number == 3
                 for key, v in geo.fields(attr) if key == 1}
        for key in (attrs | {''}) & wanted.keys():
            found[key] = found[key] or hit
        if all(found.values()):
            break
    return {rule: found[key] for key, rule in wanted.items()}


def region(entry, address):
    """GeoIP membership, without constructing a table of ranges on a small Pi."""
    match = invert = False
    size = address.max_prefixlen
    for field, block in geo.fields(entry):
        if field == 3:
            invert = bool(block)
        if field == 2 and not match:
            fields = dict(geo.fields(block))
            raw, prefix = fields[1], fields.get(2, 0)
            if len(raw) not in (4, 16) or not 0 <= prefix <= 8 * len(raw):
                raise ValueError('invalid network')
            if 8 * len(raw) == size:
                match = (int.from_bytes(raw, 'big') ^ int(address)) >> (size - prefix) == 0
    return match != invert


def categories(data, rules, dest):
    """Only scan categories that can still decide this query. First duplicate wins."""
    wanted, found = {}, {}
    for _, rule in rules:
        name, _, attrs = rule.partition(':')[2].partition('@')
        wanted.setdefault(name, {})[attrs] = rule
    for name, entry in geo.entries(data):
        if name not in wanted:
            continue
        group = wanted.pop(name)
        if isinstance(dest, str):
            found.update(site(entry, dest, group))
        else:
            found[group['']] = region(entry, dest)
        if not wanted:
            break
    return found


_scanning = threading.Lock()


def matches(state, rules, dest):
    if not rules:
        return {}
    if not _scanning.acquire(blocking=False):
        raise Failure('busy')
    try:
        asset = 'geosite.dat' if isinstance(dest, str) else 'geoip.dat'
        with open(service.rules_dir(state) + '/' + asset, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            try:
                return categories(data, rules, dest)
            except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
                return {}
    except (OSError, ValueError):
        return {}
    finally:
        _scanning.release()


def predict(state, dest):
    """As in config.build, apply rules by domain or by address, not both.
    A DNS query and a later connection to the answer need not use the same route."""
    s, domain = state.settings, isinstance(dest, str)
    rest = s['fallback'] if s['mode'] == 'custom' else 'proxy'
    pending = []
    if not domain:
        for item in config.PRIVATE if dest.version == 4 else config.PRIVATE6:
            if dest in ipaddress.ip_network(item):
                return {'route': 'direct', 'rule': item}
        pending.append(('direct', 'geoip:private'))
    rules = [(path, rule) for path, lists in zip(('proxy', 'direct'), config.lists(s))
             for rule in lists[0 if domain else 1]]
    if s['mode'] == 'split':
        rules.append(('direct', 'geosite:cn' if domain else 'geoip:cn'))
    result = {'route': rest, 'rule': ''}
    for path, rule in rules:
        if rule.startswith(('geosite:', 'geoip:')):
            pending.append((path, rule))
            continue
        if domain:
            value = rule.partition(':')[2]
            hit = dest == value or dest.endswith('.' + value)
        else:
            hit = dest in ipaddress.ip_network(rule)
        if hit:
            result = {'route': path, 'rule': rule}
            break

    hits = matches(state, pending, dest)
    for path, rule in pending:
        if rule not in hits:
            return {'route': 'unknown', 'rule': rule}
        if hits[rule] is None:
            result['approximate'] = True
        elif hits[rule]:
            result.update(route=path, rule=rule)
            break
    return result
