"""POSIX cksum: the CRC the pending token and the screen sums are made of, equal to
`printf '%s' "$x" | cksum | cut -d' ' -f1`."""


def _table():
    t = []
    for i in range(256):
        c = i << 24
        for _ in range(8):
            c = ((c << 1) ^ 0x04C11DB7) if c & 0x80000000 else (c << 1)
        t.append(c & 0xFFFFFFFF)
    return t


_T = _table()


def crc(data):
    """cksum's first field for these bytes (a str is encoded UTF-8, surrogateescape)."""
    if isinstance(data, str):
        data = data.encode("utf-8", "surrogateescape")
    c = 0
    for b in data:
        c = ((c << 8) & 0xFFFFFFFF) ^ _T[(c >> 24) ^ b]
    n = len(data)
    while n:
        c = ((c << 8) & 0xFFFFFFFF) ^ _T[(c >> 24) ^ (n & 0xFF)]
        n >>= 8
    return (~c) & 0xFFFFFFFF


def cksum(data):
    """cksum's whole output line, less the newline: "<crc> <length>"."""
    if isinstance(data, str):
        data = data.encode("utf-8", "surrogateescape")
    return "%d %d" % (crc(data), len(data))
