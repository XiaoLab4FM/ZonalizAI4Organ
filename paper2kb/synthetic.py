"""Small deterministic raster fixtures, not simulations of biological effects.

Fixed groups are assigned before drawing anything. Latent variables drive both
the rendered patterns and noisy toy targets. Rendering and target noise have
independent random streams; neither rendering nor missingness sees a label.
"""

import math
from random import Random


SIZE = 28
# Wells per fictitious lineage in each of the four fixed folds.
WELLS = ((4, 4), (2, 2, 2), (4, 3, 2, 2), (2, 2, 1))


def _texture(rng, signal, illumination):
    """A noisy grayscale grating with jitter in angle, frequency and amplitude."""
    angle = rng.uniform(0, math.tau)
    dx, dy = math.cos(angle), math.sin(angle)
    frequency = 1.25 + 0.72 * math.tanh(signal) + rng.uniform(-0.2, 0.2)
    phase = rng.uniform(0, math.tau)
    amplitude = rng.uniform(35, 65)
    offset = 125 + illumination + rng.uniform(-8, 8)
    return [
        [round(offset + amplitude * math.sin(frequency * (dx*x + dy*y) + phase)
               + rng.uniform(-12, 12)) for x in range(SIZE)]
        for y in range(SIZE)
    ]


def _ellipses(rng, signal, illumination):
    """Separated geometric shapes with independent contrast and center jitter."""
    plane = [[rng.randint(8, 45) for _ in range(SIZE)] for _ in range(SIZE)]
    for cy in (7, 20):
        for cx in (7, 20):
            x0, y0 = cx + rng.uniform(-1, 1), cy + rng.uniform(-1, 1)
            rx = rng.uniform(3.8, 4.8)
            ry = rx * (0.67 + 0.22 * math.tanh(signal) + rng.uniform(-0.07, 0.07))
            if rng.random() < 0.5:
                rx, ry = ry, rx
            for y in range(cy - 6, cy + 7):
                for x in range(cx - 6, cx + 7):
                    if ((x - x0) / rx) ** 2 + ((y - y0) / ry) ** 2 <= 1:
                        plane[y][x] = round(illumination + rng.randint(170, 223))
    return plane


def _wells(latent, pixels, targets):
    rows = []
    for fold, lineages in enumerate(WELLS):
        # Include both tails of the latent distribution in the first group
        # so each tiny test fold admits class metrics without resampling it.
        tail = latent.choice((-1, 1)) * latent.uniform(1.6, 2.0)
        for lineage, wells in enumerate(lineages):
            offset = latent.uniform(-0.5, 0.5)
            illumination = pixels.uniform(-14, 14)
            for well in range(wells):
                effect = (tail, -tail)[well] if lineage == 0 and well < 2 else latent.gauss(0, 1)
                signal = offset + effect
                appearance = signal + pixels.gauss(0, 0.7)
                missing = pixels.randrange(4) if pixels.random() < 0.55 else None
                planes = [None if day == missing else
                          _texture(pixels, appearance + day * 0.1, illumination)
                          for day in range(4)]
                rows.append({
                    "id": f"a-{fold}-{lineage}-{well}", "lineage": f"l-{fold}-{lineage}",
                    "fold": fold, "brightfield": planes,
                    "label": int(signal + targets.uniform(-1, 1) > 0),
                })
    return rows


def _fields(latent, pixels, targets):
    rows = []
    for batch in range(8):
        illumination = pixels.uniform(-14, 14)
        for spot in range(2):
            offset = latent.gauss(0, 0.8)
            for view in range(2):
                shape = offset + latent.gauss(0, 0.5)
                texture = offset + latent.gauss(0, 0.8)
                dapi = _ellipses(pixels, shape, illumination)
                actin = _texture(pixels, texture, illumination)
                target = 50 + 16 * math.tanh(shape) + 12 * math.tanh(texture) + targets.gauss(0, 12)
                rows.append({
                    "id": f"b-{batch}-{spot}-{view}", "batch": f"batch-{batch}",
                    "spot": f"spot-{batch}-{spot}", "fold": batch // 2,
                    "DAPI": dapi, "Actin": actin, "label": round(max(0, min(100, target)), 2),
                })
    return rows


def demo(seed: int = 42) -> dict:
    """Return separate synthetic A and B rows in fixed group order, without scores."""
    if type(seed) is not int:
        raise ValueError("expected an integer seed")
    return {
        task: generate(*(Random(f"{seed}:{task}:{stream}") for stream in ("latent", "pixels", "targets")))
        for task, generate in (("A", _wells), ("B", _fields))
    }
