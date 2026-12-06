"""合成像素哨兵定义；此模块不调用图形 API。"""

DARK = bytes((22, 25, 28))
LIGHT = bytes((234, 236, 238))
ON = bytes((43, 198, 111))
OFF = bytes((157, 163, 174))
POINTS = (
    [(11 + 7 * i, 12) for i in range(16)]
    + [(11 + 7 * i, 84) for i in range(8)]
    + [(16, 48)]
)
ROI = (8, 8, 114, 82)


def decode(raw):
    if len(raw) != 75:
        return None
    codes = []
    for start, bits in ((0, 16), (16, 8)):
        code = 0
        for bit in range(bits):
            p = raw[(start + bit) * 3 : (start + bit + 1) * 3]
            if p == LIGHT:
                code |= 1 << bit
            elif p != DARK:
                return None
        codes.append(code)
    return tuple(codes) if raw[-3:] == (ON if codes[1] else OFF) else None


def extract(bgra, width):
    result = bytearray()
    for x, y in POINTS:
        i = ((y - ROI[1]) * width + x - ROI[0]) * 4
        result.extend((bgra[i + 2], bgra[i + 1], bgra[i]))
    return bytes(result)
