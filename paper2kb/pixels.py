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


def _pgm(stream):
    tokens = _tokens(stream)

    def number():
        value = next(tokens, b"")
        if not value.isdigit():
            raise ValueError("missing or invalid PGM number")
        return int(value)

    magic = next(tokens, None)
    width, height = number(), number()
    _check_size(width, height)
    if magic not in (b"P2", b"P5") or number() != 255:
        raise ValueError("only P2/P5 PGM with maxval 255 is supported")
    if magic == b"P5":
        # Pixel zero may itself be a whitespace byte or '#'.
        plane = stream.read(width * height + 1)
        if len(plane) != width * height:
            raise ValueError("invalid P5 raster length")
        return [list(plane[i:i + width]) for i in range(0, len(plane), width)]
    rows = [[number() for _ in range(width)] for _ in range(height)]
    if next(tokens, None) is not None or any(max(row) > 255 for row in rows):
        raise ValueError("invalid P2 raster")
    return rows


class _LocalImage(list):
    """Keep local scale declarations separate from demo defaults."""

    def __init__(self, rows, scale_id, isotropic_pixels):
        super().__init__(rows)
        self.scale_id = scale_id
        self.isotropic_pixels = isotropic_pixels


def read_image(path: Path, *, synthetic=False, scale_id=None, isotropic_pixels=False) -> list:
    """Read one uint8 PGM, or optional Pillow L JPEG/TIFF/PNG.

    Local files without an explicit verified scale produce a baseline vector
    only. ``synthetic=True`` is exclusively for replaying exported demo rasters.
    """
    if type(synthetic) is not bool or type(isotropic_pixels) is not bool:
        raise ValueError("synthetic and isotropic_pixels require boolean declarations")
    if scale_id is not None and (synthetic or not isinstance(scale_id, str)
                                 or not scale_id.strip() or scale_id != scale_id.strip()
                                 or scale_id in SCALE_IDS.values()):
        raise ValueError("supply a verified local scale, not a demo scale")
    rows = _decode(path)
    return rows if synthetic else _LocalImage(rows, scale_id, isotropic_pixels)


def _decode(path):
    suffix = path.suffix.lower()
    if suffix == ".pgm":
        with path.open("rb") as stream:
            return _pgm(stream)
    formats = {".jpg": "JPEG", ".jpeg": "JPEG", ".tif": "TIFF", ".tiff": "TIFF", ".png": "PNG"}
    if suffix not in formats:
        raise ValueError("expected a local PGM, JPEG, TIFF or PNG")
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError("install Pillow for JPEG/TIFF/PNG, or supply an 8-bit PGM") from exc
    with path.open("rb") as stream:
        # Pillow may expand sub-byte grayscale PNGs to L. Reject that conversion.
        if suffix == ".png" and stream.read(26)[24:26] != b"\x08\x00":
            raise ValueError("expected grayscale 8-bit PNG")
        stream.seek(0)
        with Image.open(stream, formats=[formats[suffix]]) as image:
            width, height = image.size
            _check_size(width, height)
            if image.mode != "L" or getattr(image, "n_frames", 1) != 1:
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
