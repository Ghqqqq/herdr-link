"""QR Model 2, byte mode, error correction M, versions 1 through 6."""

# Data codewords, equal-length blocks, parity codewords per block.
_LAYOUT = ((16, 1, 10), (28, 1, 16), (44, 1, 26), (64, 2, 18), (86, 2, 24), (108, 4, 16))


def _multiply(a, b):
    product = 0
    while b:
        if b & 1:
            product ^= a
        b >>= 1
        a = (a << 1) ^ (0x11d if a & 128 else 0)
    return product


def _parity(data, count):
    # Reed-Solomon generator with roots 1, 2, 4, ... in GF(256).
    generator = [1]
    root = 1
    for _ in range(count):
        generator.append(0)
        for i in range(len(generator) - 1, 0, -1):
            generator[i] ^= _multiply(generator[i - 1], root)
        root = _multiply(root, 2)
    work = list(data) + [0] * count
    for i in range(len(data)):
        coefficient = work[i]
        for j, term in enumerate(generator):
            work[i + j] ^= _multiply(term, coefficient)
    return work[-count:]


def _codewords(payload, capacity, blocks, parity):
    # 0100 + eight-bit byte count + payload + four-bit terminator.
    value = (4 << 8 | len(payload)) << (8 * len(payload))
    value |= int.from_bytes(payload, "big")
    data = (value << 4).to_bytes(len(payload) + 2, "big")
    data += (b"\xec\x11" * capacity)[:capacity-len(data)]
    size = capacity // blocks
    pieces = [data[i:i+size] for i in range(0, capacity, size)]
    checks = [_parity(piece, parity) for piece in pieces]
    return bytes(byte for group in (pieces, checks) for col in zip(*group) for byte in col)


def _format(grid, mask):
    # Level M contributes two zero bits before the mask number.
    remainder = mask << 10
    for shift in range(2, -1, -1):
        if remainder & (1 << (10 + shift)):
            remainder ^= 0x537 << shift
    bits = ((mask << 10) | remainder) ^ 0x5412
    n = len(grid)
    for i in range(15):
        dark = bool(bits & (1 << i))
        if i < 8:
            grid[i if i < 6 else i + 1][8] = dark
            grid[8][n - 1 - i] = dark
        else:
            grid[8][7 if i == 8 else 14 - i] = dark
            grid[n - 15 + i][8] = dark
    grid[n - 8][8] = True


def _template(n):
    grid = [[None] * n for _ in range(n)]
    for i in range(n):
        grid[i][6] = grid[6][i] = i % 2 == 0
    for x, y in ((3, 3), (n-4, 3), (3, n-4)):
        for row in range(max(0, y-4), min(y+5, n)):
            for col in range(max(0, x-4), min(x+5, n)):
                grid[row][col] = max(abs(x-col), abs(y-row)) not in (2, 4)
    if n > 21:  # only one alignment pattern before version 7
        for y in range(-2, 3):
            for x in range(-2, 3):
                grid[n-7+y][n-7+x] = max(abs(x), abs(y)) != 1
    _format(grid, 0)
    return grid


_MASKS = (
    lambda x, y: (x+y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x+y) % 3 == 0,
    lambda x, y: (y//2 + x//3) % 2 == 0,
    lambda x, y: x*y % 2 + x*y % 3 == 0,
    lambda x, y: (x*y % 2 + x*y % 3) % 2 == 0,
    lambda x, y: ((x+y) % 2 + x*y % 3) % 2 == 0,
)


def _penalty(grid):
    n = len(grid)
    cost = 0
    for row in [*grid, *zip(*grid)]:
        length = 0
        last = None
        for cell in row:
            length = length + 1 if cell == last else 1
            last = cell
            if length >= 5:
                cost += 3 if length == 5 else 1
        line = "".join("1" if dark else "0" for dark in row)
        cost += 40 * (line.count("10111010000") + line.count("00001011101"))
    for y in range(1, n):
        for x in range(1, n):
            if grid[y][x] == grid[y-1][x] == grid[y][x-1] == grid[y-1][x-1]:
                cost += 3
    return cost + 10 * (abs(20 * sum(map(sum, grid)) - 10 * n*n) // (n*n))


def qr(text: str) -> list[list[bool]]:
    """Dark modules are True. Add a four-module white margin when drawing."""
    payload = text.encode("utf-8")
    for version, layout in enumerate(_LAYOUT, 1):
        if len(payload) + 2 <= layout[0]:
            break
    else:
        raise ValueError("QR payload exceeds 106 bytes")
    words = _codewords(payload, *layout)
    bits = (bool(byte & (1 << k)) for byte in words for k in range(7, -1, -1))
    n = version * 4 + 17
    base = _template(n)
    cells = []
    upwards = True
    for right in range(n - 1, 0, -2):
        if right <= 6:
            right -= 1  # skip the timing column
        for y in (reversed(range(n)) if upwards else range(n)):
            for x in (right, right-1):
                if base[y][x] is None:
                    cells.append((x, y, next(bits, False)))
        upwards = not upwards

    def candidate(index):
        grid = [row[:] for row in base]
        _format(grid, index)
        mask = _MASKS[index]
        for x, y, value in cells:
            grid[y][x] = value ^ mask(x, y)
        return grid

    return min(map(candidate, range(8)), key=_penalty)
