"""Bounded protobuf wire access for the particular messages used by agy.

No recursive traversal. Index fields only when a known message is opened.
A buffer can also be a read-only SQLite blob, so skipping media is a seek.
"""
from ._files import FeedUnavailable


def require(condition):
    if not condition:
        raise FeedUnavailable("unsupported")


def _varint(buf, pos, end):
    number = 0
    for shift in range(0, 70, 7):
        require(pos < end)
        byte = buf[pos]
        pos += 1
        require(shift < 63 or byte <= 1)
        number |= (byte & 127) << shift
        if byte < 128:
            return number, pos
    raise FeedUnavailable("unsupported")


class Message:
    __slots__ = ("_buf", "_fields")

    def __init__(self, buf=b"", start=0, end=None):
        self._buf = buf
        self._fields = {}
        pos = start
        end = len(buf) if end is None else end
        count = 0
        while pos < end:
            count += 1
            require(count <= 65536)
            tag, pos = _varint(buf, pos, end)
            field, wire = divmod(tag, 8)
            require(0 < field < 1 << 29)
            if wire == 0:
                value, pos = _varint(buf, pos, end)
            elif wire == 2:
                size, pos = _varint(buf, pos, end)
                value = (pos, pos + size)
                pos += size
            else:
                require(wire in (1, 5))
                pos += 8 if wire == 1 else 4
                value = None
            require(pos <= end)
            self._fields.setdefault(field, []).append(value)

    def __contains__(self, key):
        return key in self._fields

    def only(self, *keys):
        return self._fields.keys() <= set(keys)

    def _one(self, key, default):
        if key not in self:
            return default
        values = self._fields[key]
        require(len(values) == 1)
        return values[0]

    def number(self, key):
        n = self._one(key, 0)
        require(isinstance(n, int))
        return n

    def _ranges(self, key, limit):
        values = self._fields.get(key, ())
        require(len(values) <= limit)
        for value in values:
            require(isinstance(value, tuple))
            yield value

    def many(self, key, limit=1024):
        for start, end in self._ranges(key, limit):
            yield Message(self._buf, start, end)

    def child(self, key):
        return next(self.many(key, 1), Message())

    def strings(self, key, limit=1024):
        for start, end in self._ranges(key, limit):
            require(end - start <= 8 * 1024 * 1024)
            try:
                yield self._buf[start:end].decode("utf-8")
            except UnicodeError as exc:
                raise FeedUnavailable("unsupported") from exc

    def text(self, key, limit=None):
        if limit is not None:
            for start, end in self._ranges(key, 1):
                if end - start > limit:
                    # A preview can end in the middle of a UTF-8 character.
                    return self._buf[start:start + limit].decode("utf-8", "ignore")
        return next(self.strings(key, 1), "")

