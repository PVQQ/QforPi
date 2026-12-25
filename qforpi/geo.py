"""Reads geoip.dat and geosite.dat, which are protobuf lists of categories."""
import hashlib
import ipaddress
import re


def fields(data):
    """Yield (number, value) for each field. Length-delimited ones give a memoryview."""
    data = memoryview(data)
    pos, end = 0, len(data)

    def varint():
        nonlocal pos
        value = shift = 0
        while True:
            if pos >= end or shift > 63:
                raise ValueError('bad rule file')
            byte = data[pos]
            pos += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
            shift += 7

    while pos < end:
        key = varint()
        value = varint()
        if key & 7 == 2:
            if value > end - pos:
                raise ValueError('bad rule file')
            value, pos = data[pos:pos + value], pos + value
        elif key & 7:
            raise ValueError('bad rule file')
        yield key >> 3, value


def entries(data):
    """Yield the name of each category, in lower case, with its bytes. Xray only finds
    names that the file has in upper case."""
    for number, entry in fields(data):
        if number == 1:
            for sub, value in fields(entry):
                if sub == 1:
                    name = bytes(value).decode('utf8', 'replace')
                    if name == name.upper():
                        yield name.lower(), entry
                    break


def categories(data):
    try:
        return {name for name, _ in entries(data)}
    except (ValueError, TypeError):
        return set()


def ranges(data, category):
    """Return the sorted, merged (first, last) pairs of a GeoIP category: IPv4, IPv6."""
    found = {4: [], 6: []}
    for name, entry in entries(data):
        # Xray uses the first entry with a matching name, so this does too.
        if name != category.lower():
            continue
        for number, block in fields(entry):
            if number == 3 and block:
                raise ValueError('inverted category')
            if number != 2:
                continue
            ip, bits = b'', 0
            for sub, value in fields(block):
                if sub == 1:
                    ip = bytes(value)
                elif sub == 2:
                    bits = value
            if len(ip) not in (4, 16) or bits > len(ip) * 8:
                raise ValueError('bad rule file')
            size = 1 << (len(ip) * 8 - bits)
            first = int.from_bytes(ip, 'big') & ~(size - 1)
            found[4 if len(ip) == 4 else 6].append((first, first + size - 1))
        return merge(found[4]), merge(found[6])
    raise ValueError('no such category')


def merge(pairs):
    out = []
    for first, last in sorted(pairs):
        if out and first <= out[-1][1] + 1:
            if last > out[-1][1]:
                out[-1] = (out[-1][0], last)
        else:
            out.append((first, last))
    return out


def subtract(pairs, cut):
    """Remove the pairs in cut. Both are sorted and merged."""
    out = []
    i = 0
    for first, last in pairs:
        while i < len(cut) and cut[i][1] < first:
            i += 1
        j = i
        while j < len(cut) and cut[j][0] <= last:
            if cut[j][0] > first:
                out.append((first, cut[j][0] - 1))
            first = cut[j][1] + 1
            j += 1
        if first <= last:
            out.append((first, last))
    return out


def network(text):
    """Return the version and the (first, last) pair of an address or a prefix."""
    n = ipaddress.ip_network(text, strict=False)
    return n.version, (int(n.network_address), int(n.broadcast_address))


# How a domain starts: its type, 2 with subdomains or 3 exact, and the length of its value
DOMAIN = re.compile(rb'\x08([\x02\x03])\x12([\x01-\x7f])', re.S)


def listed(data, names, groups):
    """Return those of the names that belong to one of the Geosite categories."""
    wanted, found = {}, set()
    for host in names:
        parts = host.split('.')
        for kind, value in [(3, host)] + [(2, '.'.join(parts[i:])) for i in range(len(parts) - 1)]:
            wanted.setdefault((bytes([kind]), value.encode()), []).append(host)
    try:
        for name, entry in entries(data):
            if name not in groups:
                continue
            entry = bytes(entry)
            for m in DOMAIN.finditer(entry):
                at = m.end()
                found.update(wanted.get((m[1], entry[at:at + m[2][0]]), ()))
    except ValueError:
        pass
    return found


def digest(data):
    return hashlib.sha256(data).hexdigest()
