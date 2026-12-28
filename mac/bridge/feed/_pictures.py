"""Picture headers and record locations. Never keep a data URL in a projection."""
from base64 import b64decode
from dataclasses import dataclass
import re
from struct import unpack_from, error as StructError

MAX_BYTES = 32 * 1024 * 1024
MAX_PIXELS = 64_000_000
_URL = re.compile(r"data:image/[a-z0-9.+-]+;base64,", re.I)


@dataclass(frozen=True, slots=True)
class Header:
    format: str
    width: int
    height: int
    orientation: int = 1

    def size(self):
        if self.orientation in (5, 6, 7, 8):
            return dict(w=self.height, h=self.width)
        return dict(w=self.width, h=self.height)


def _orientation(exif):
    if exif.startswith(b"Exif\0\0"):
        exif = exif[6:]
    if exif[:4] not in (b"II*\0", b"MM\0*"):
        return 1
    order = "<" if exif.startswith(b"II") else ">"
    try:
        offset, = unpack_from(order + "I", exif, 4)
        count, = unpack_from(order + "H", exif, offset)
        for i in range(min(count, 1024)):
            tag, kind, n, value = unpack_from(order + "HHIH", exif, offset + 2 + i * 12)
            if tag == 274 and kind == 3 and n == 1 and 1 <= value <= 8:
                return value
    except StructError:
        pass
    return 1


def segments(data):
    """JPEG markers up to the first scan, including the two-byte lengths."""
    i = 2
    while i < len(data):
        start = i
        if data[i] != 255:
            raise ValueError
        while data[i] == 255:
            i += 1
        marker = data[i]
        i += 1
        size, = unpack_from(">H", data, i)
        if size < 2:
            raise ValueError
        yield marker, start, i + 2, i + size
        if marker == 0xda:
            break
        i += size


def _boxes(data, i, end):
    while i + 8 <= min(len(data), end):
        size, kind = unpack_from(">I4s", data, i)
        head = 8
        if size == 1:
            size, = unpack_from(">Q", data, i + 8)
            head = 16
        if size < head:
            break
        yield kind, i + head, i + size
        i += size


def _heic(data):
    # HEIF can describe dozens of tiles, a thumbnail, and one display image.
    # Follow the primary item's property associations, not the first ispe.
    primary = None
    properties, associations = [], {}
    for kind, start, end in _boxes(data, 0, len(data)):
        if kind != b"meta":
            continue
        for name, p, stop in _boxes(data, start + 4, end):
            if name == b"pitm":
                primary, = unpack_from(">I" if data[p] else ">H", data, p + 4)
            if name != b"iprp":
                continue
            for box, q, last in _boxes(data, p, stop):
                if box == b"ipco":
                    properties = list(_boxes(data, q, last))
                if box != b"ipma":
                    continue
                wide, large = data[q], data[q + 3] & 1
                count, = unpack_from(">I", data, q + 4)
                q += 8
                for _ in range(min(count, 4096)):
                    item, n = unpack_from(">IB" if wide else ">HB", data, q)
                    q += 5 if wide else 3
                    indices = unpack_from(f">{n}{'H' if large else 'B'}", data, q)
                    associations[item] = [i & (32767 if large else 127) for i in indices]
                    q += n * (2 if large else 1)
    w = h = rotation = 0
    mirror = None
    for index in associations.get(primary, ()):
        if not 0 < index <= len(properties):
            continue
        name, p, _ = properties[index - 1]
        if name == b"ispe":
            w, h = unpack_from(">II", data, p + 4)
        elif name == b"irot":
            rotation = data[p] & 3  # quarter turns counterclockwise
        elif name == b"imir":
            mirror = data[p] & 1
    orientations = {None: (1, 8, 3, 6), 0: (2, 7, 4, 5), 1: (4, 5, 2, 7)}
    return Header("heic", w, h, orientations[mirror][rotation])


def _chunk_orientation(data, offset, webp, more):
    # WebP commonly stores EXIF after the compressed frame. Fetch just the
    # chunk headers and the EXIF block, skipping the frame by length.
    def read(i, n):
        if more and i + n > len(data):
            return more(i, n)
        return data[i:i + n]

    for _ in range(256):
        raw = read(offset, 8)
        if len(raw) != 8:
            break
        if webp:
            tag, size = unpack_from("<4sI", raw)
            step = 8 + size + (size & 1)
        else:
            size, tag = unpack_from(">I4s", raw)
            if tag in (b"IDAT", b"IEND"):
                break
            step = 12 + size
        if tag == (b"EXIF" if webp else b"eXIf"):
            return _orientation(read(offset + 8, min(65536, size)))
        offset += step
    return 1


def _header(data, more):
    orientation = 1
    if data.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"):
        w, h = unpack_from(">II", data, 16)
        return Header("png", w, h, _chunk_orientation(data, 33, False, more))
    if data.startswith((b"GIF87a", b"GIF89a")):
        return Header("gif", *unpack_from("<HH", data, 6))
    if data.startswith(b"\xff\xd8"):
        for marker, _, i, end in segments(data):
            if marker == 0xe1 and data.startswith(b"Exif\0\0", i):
                orientation = _orientation(data[i:end])
            if 0xc0 <= marker <= 0xcf and marker not in (0xc4, 0xc8, 0xcc):
                h, w = unpack_from(">HH", data, i + 1)
                return Header("jpg", w, h, orientation)
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        tag = data[12:16]
        if tag == b"VP8X":
            if len(data) < 30:
                return
            w = int.from_bytes(data[24:27], "little") + 1
            h = int.from_bytes(data[27:30], "little") + 1
            if data[20] & 8:
                orientation = _chunk_orientation(data, 30, True, more)
            return Header("webp", w, h, orientation)
        if tag == b"VP8L" and data[20] == 47:
            size, = unpack_from("<I", data, 21)
            return Header("webp", (size & 16383) + 1, ((size >> 14) & 16383) + 1)
        if tag == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            w, h = unpack_from("<HH", data, 26)
            return Header("webp", w & 16383, h & 16383)
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"):
        return _heic(data)


def header(data, more=None):
    try:
        value = _header(data, more)
        if value and value.width and value.height:
            return value
    except (StructError, IndexError, ValueError):
        pass


def decode(value, start=0):
    if len(value) - start > 4 * ((MAX_BYTES + 2) // 3):
        raise ValueError
    return b64decode(value[start:], validate=True)


@dataclass(frozen=True, slots=True)
class Picture:
    path: tuple                  # JSON keys and indices of the original value
    start: int                   # first base64 character
    size: dict


def collect(values):
    """Keep original indices, so an unreadable header cannot shift a later lookup."""
    found = []
    for path, value, url in values:
        if not isinstance(value, str):
            continue
        match = _URL.match(value)
        if url and not match:
            continue
        start = match.end() if match else 0
        def more(i, n):
            # One base64 quartet represents three bytes.
            offset = start + 4 * (i // 3)
            end = start + 4 * ((i + n + 2) // 3)
            return b64decode(value[offset:end], validate=True)[i % 3:i % 3 + n]

        for limit in (512, 8192, 262144):
            try:
                data = b64decode(value[start:start + limit], validate=True)
            except ValueError:
                break
            info = header(data, more)
            if info:
                found.append(Picture(path, start, info.size()))
                break
            if len(value) <= start + limit or not (data.startswith(b"\xff\xd8") or data[4:8] == b"ftyp"):
                break
        if len(found) == 12:
            break
    return tuple(found)
