"""Single-plane uint8 input and offline, unreviewed measurement candidates.

``extract`` receives neither records nor targets. Its vector is [mean, population
standard deviation] in raw gray levels. Its measurement is an input for
``rules.evaluate``; it is not an approved feature or a clinical result.

Plain lists and SCALE_IDS are for synthetic rasters only. For local files pass
the read_image result directly, without converting to a plain list. The caller
must verify channel identity, common acquisition scale and isotropic pixels.
No automatic normalization, resizing or channel selection.
"""

import math
import struct
import zlib
from collections import Counter
from pathlib import Path


SCALE_IDS = {"A": "mock-a1", "B": "mock-b1"}
MAX_PIXELS = 4096 * 4096


def _check_size(width, height):
    if width <= 0 or height <= 0 or width * height > MAX_PIXELS:
        raise ValueError("invalid or oversized image")


def _tokens(stream):
    """PGM header/P2 tokens; stop immediately after the final P5 separator."""
    token = bytearray()
    while byte := stream.read(1):
        if byte == b"#":
            stream.readline()
        elif not byte.isspace():
            token.extend(byte)
            if len(token) > 12:
                raise ValueError("invalid PGM token")
            continue
        if token:
            if byte == b"\r" and stream.peek(1)[:1] == b"\n":
                stream.read(1)
            yield bytes(token)
            token.clear()
    if token:
        yield bytes(token)


def _gray(data, channels):
    if channels == 1:
        return list(data)
    if not data[::3] == data[1::3] == data[2::3]:
        raise ValueError("RGB data must replicate a single grayscale plane")
    return list(data[::3])


def _pnm(stream, ppm):
    tokens = _tokens(stream)

    def number():
        value = next(tokens, b"")
        if not value.isdigit():
            raise ValueError("missing or invalid PGM number")
        return int(value)

    magic = next(tokens, None)
    width, height = number(), number()
    _check_size(width, height)
    if magic not in ((b"P3", b"P6") if ppm else (b"P2", b"P5")) or number() != 255:
        raise ValueError("expected PGM or grayscale PPM with maxval 255")
    channels = 3 if ppm else 1
    width *= channels
    if magic in (b"P5", b"P6"):
        # Pixel zero may itself be a whitespace byte or '#'.
        plane = stream.read(width * height + 1)
        if len(plane) != width * height:
            raise ValueError("invalid P5 raster length")
        return [_gray(plane[i:i + width], channels) for i in range(0, len(plane), width)]
    rows = [[number() for _ in range(width)] for _ in range(height)]
    if next(tokens, None) is not None or any(max(row) > 255 for row in rows):
        raise ValueError("invalid P2 raster")
    return [_gray(row, channels) for row in rows]


def _png(stream):
    """Non-interlaced 8-bit PNG. Reject transparency, palettes and animation."""
    if stream.read(8) != b"\x89PNG\r\n\x1a\n":
        raise ValueError("invalid PNG")
    compressed = bytearray()
    stride = 0
    while True:
        header = stream.read(8)
        if len(header) != 8:
            raise ValueError("truncated PNG header")
        size, kind = struct.unpack(">I4s", header)
        if size > 4 * MAX_PIXELS or len(compressed) + size > 4 * MAX_PIXELS:
            raise ValueError("oversized PNG chunk")
        chunk = stream.read(size)
        if len(chunk) != size or stream.read(4) != struct.pack(">I", zlib.crc32(kind + chunk)):
            raise ValueError("invalid PNG chunk")
        if kind == b"IHDR" and not stride and size == 13:
            width, height, depth, color, method, filt, interlace = struct.unpack(">IIBBBBB", chunk)
            _check_size(width, height)
            if depth != 8 or color not in (0, 2) or method or filt or interlace:
                raise ValueError("expected one non-interlaced 8-bit grayscale PNG")
            channels = 1 if color == 0 else 3
            stride = width * channels
        elif not stride or kind in (b"tRNS", b"acTL", b"fcTL", b"fdAT"):
            raise ValueError("unsupported PNG layout")
        elif kind == b"IDAT":
            compressed.extend(chunk)
        elif kind == b"IEND" and not size and not stream.read(1):
            break
        elif kind[:1].isupper():
            raise ValueError("unsupported PNG chunk")
    decoder = zlib.decompressobj()
    expected = height * (stride + 1)
    try:
        raw = decoder.decompress(compressed, expected + 1)
    except zlib.error as exc:
        raise ValueError("invalid PNG stream") from exc
    if len(raw) != expected or not decoder.eof or decoder.unused_data:
        raise ValueError("invalid PNG raster size")
    rows, above = [], bytearray(stride)
    for offset in range(0, len(raw), stride + 1):
        kind = raw[offset]
        if kind > 4:
            raise ValueError("unsupported PNG row filter")
        row = bytearray(raw[offset+1:offset+1+stride])
        if kind:
            for i in range(stride):
                a = row[i-channels] if i >= channels else 0
                b = above[i]
                if kind == 4:  # Paeth predictor, ties prefer left, then above.
                    c = above[i-channels] if i >= channels else 0
                    p = a + b - c
                    pred = min((a, b, c), key=lambda v: abs(p-v))
                else:
                    pred = a if kind == 1 else b if kind == 2 else (a+b)//2
                row[i] = (row[i] + pred) & 255
        rows.append(_gray(row, channels))
        above = row
    return rows


class _LocalImage(list):
    """Keep local scale declarations separate from demo defaults."""

    def __init__(self, rows, scale_id, isotropic_pixels):
        super().__init__(rows)
        self.scale_id = scale_id
        self.isotropic_pixels = isotropic_pixels


def read_image(path: Path, *, synthetic=False, scale_id=None, isotropic_pixels=False) -> list:
    """Read one grayscale plane. Unsigned 16-bit TIFF requires a declared scale.

    Local files without an explicit verified scale produce a baseline vector
    only. ``synthetic=True`` is exclusively for replaying exported demo rasters.
    """
    if type(synthetic) is not bool or type(isotropic_pixels) is not bool:
        raise ValueError("synthetic and isotropic_pixels require boolean declarations")
    if scale_id is not None and (synthetic or not isinstance(scale_id, str)
                                 or not scale_id.strip() or scale_id != scale_id.strip()
                                 or scale_id in SCALE_IDS.values()):
        raise ValueError("supply a verified local scale, not a demo scale")
    rows = _decode(path, scale_id)
    return rows if synthetic else _LocalImage(rows, scale_id, isotropic_pixels)


def _decode(path, scale_id):
    suffix = path.suffix.lower()
    if suffix in (".pgm", ".ppm", ".png"):
        with path.open("rb") as stream:
            return _png(stream) if suffix == ".png" else _pnm(stream, suffix == ".ppm")
    formats = {".jpg": "JPEG", ".jpeg": "JPEG", ".tif": "TIFF", ".tiff": "TIFF"}
    if suffix not in formats:
        raise ValueError("expected a local PGM, PPM, JPEG, TIFF or PNG")
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError("install Pillow for JPEG/TIFF, or supply an 8-bit PGM") from exc
    with path.open("rb") as stream:
        with Image.open(stream, formats=[formats[suffix]]) as image:
            width, height = image.size
            _check_size(width, height)
            if getattr(image, "n_frames", 1) != 1:
                raise ValueError("expected a single frame")
            if image.format == "TIFF" and image.mode in ("I;16", "I;16B", "I;16L"):
                if not scale_id or image.tag_v2.get(258) not in ((16,), 16):
                    raise ValueError("16-bit TIFF requires an explicit scale_id")
                # Fixed 0..65535 mapping; no image- or cohort-dependent normalization.
                values = struct.iter_unpack(">H" if image.mode == "I;16B" else "<H", image.tobytes())
                return [[(next(values)[0] + 128) // 257 for _ in range(width)] for _ in range(height)]
            if image.mode != "L":
                raise ValueError("expected one 8-bit grayscale plane; for RGB JPEG verify the "
                                 "permitted channel and export it separately as grayscale PGM")
            if image.format == "TIFF" and image.tag_v2.get(258) not in ((8,), 8):
                raise ValueError("expected 8-bit TIFF without scaling")
            plane = image.tobytes()
    return [list(plane[i:i + width]) for i in range(0, len(plane), width)]


def _texture(image, channel, scale, day):
    """Each one-pixel horizontal and vertical neighbor is counted once."""
    if min(len(image), len(image[0])) < 2:
        return None
    bins = Counter()
    for y, row in enumerate(image):
        for x, pixel in enumerate(row):
            level = pixel >> 4
            if x:
                bins["h", row[x - 1] >> 4, level] += 1
            if y:
                bins["v", image[y - 1][x] >> 4, level] += 1
    item = {
        "source": "pixels-glcm16-hv-v1", "unit": "pairs", "scale_id": scale,
        "channel": channel, "mask_source": "none", "levels": 16, "distance_px": 1,
        "valid_pairs_only": True,
        "value": [[*key, n] for key, n in sorted(bins.items())],
    }
    if day is not None:
        item["day"] = day
    return item


def _dimensions(image, scale):
    """Demo proxy: 8-connected bright components, not validated nuclear masks.

    Discard edge-touching, tiny and degenerate components. Use the minor and
    major diameters of the equal-second-moment ellipse of each pixel cloud.
    """
    width, height = len(image[0]), len(image)
    foreground = [bytearray(v >= 128 for v in row) for row in image]
    nuclei = []
    for y in range(height):
        for x in range(width):
            if not foreground[y][x]:
                continue
            foreground[y][x] = 0
            stack = [(x, y)]
            n = sx = sy = sxx = syy = sxy = 0
            boundary = False
            while stack:
                col, row = stack.pop()
                n += 1
                sx += col
                sy += row
                sxx += col * col
                syy += row * row
                sxy += col * row
                boundary |= col in (0, width - 1) or row in (0, height - 1)
                for j in range(max(0, row - 1), min(height, row + 2)):
                    for i in range(max(0, col - 1), min(width, col + 2)):
                        if foreground[j][i]:
                            foreground[j][i] = 0
                            stack.append((i, j))
            if boundary or n < 4:
                continue
            # n² times the population covariance; center in integer arithmetic.
            xx, yy, xy = n * sxx - sx * sx, n * syy - sy * sy, n * sxy - sx * sy
            gap = math.hypot(xx - yy, 2 * xy)
            if xx + yy <= gap:
                continue
            nuclei.append({
                "id": f"component-{len(nuclei)}", "valid": True, "boundary": False,
                "width": 4 * math.sqrt((xx + yy - gap) / 2) / n,
                "length": 4 * math.sqrt((xx + yy + gap) / 2) / n,
            })
    if not nuclei:
        return None
    return {
        "source": "pixels-components128-v1", "unit": "px", "scale_id": scale,
        "channel": "DAPI", "mask_source": "DAPI_only", "isotropic_pixels": True,
        "value": nuclei,
    }


def extract(task, channel, image, *, day=None) -> dict:
    """One permitted plane at a time. Missing measurements stay None, not zero."""
    if task == "A":
        if channel != "brightfield" or type(day) is not int or day not in range(4):
            raise ValueError("A accepts only D0–D3 brightfield")
    elif task != "B" or channel not in ("DAPI", "Actin") or day is not None:
        raise ValueError("B accepts only concurrent DAPI or Actin")
    if not isinstance(image, list) or not image or not isinstance(image[0], list):
        raise ValueError("expected a two-dimensional uint8 plane")
    width, height = len(image[0]), len(image)
    _check_size(width, height)
    total = squares = 0
    for row in image:
        if not isinstance(row, list) or len(row) != width:
            raise ValueError("ragged image")
        for value in row:
            if type(value) is not int or not 0 <= value <= 255:
                raise ValueError("expected integer pixels in [0,255]")
            total += value
            squares += value * value
    n = width * height
    scale = image.scale_id if isinstance(image, _LocalImage) else SCALE_IDS[task]
    measurement = None
    if scale and channel != "DAPI":
        measurement = _texture(image, channel, scale, day)
    elif scale and (not isinstance(image, _LocalImage) or image.isotropic_pixels):
        measurement = _dimensions(image, scale)
    return {"vector": [total / n, math.sqrt(n * squares - total * total) / n],
            "measurement": measurement}
