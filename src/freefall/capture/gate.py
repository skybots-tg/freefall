"""Pure-Pillow image helpers: downscale, JPEG encode and change gating."""
from __future__ import annotations

import io

from PIL import Image, ImageChops, ImageStat

THUMB = (96, 60)
# A finer thumbnail catches small changes the mean misses: a new chat message,
# text typed into a field, a ticked box. A pixel there counts as changed when
# its gray level moves by more than FINE_DELTA, and a change needs FINE_PIXELS
# of them: one typed letter moves 4 to 7, a blinking text caret at most 2.
FINE = (192, 108)
FINE_DELTA = 24
FINE_PIXELS = 3


def fit_size(width: int, height: int, max_edge: int) -> tuple[int, int]:
    """Size with the long edge capped at max_edge, aspect kept, never upscaled."""
    long_edge = max(width, height)
    if long_edge <= max_edge:
        return width, height
    s = max_edge / long_edge
    return max(1, round(width * s)), max(1, round(height * s))


def downscale(img: Image.Image, max_edge: int) -> Image.Image:
    size = fit_size(img.width, img.height, max_edge)
    if size == img.size:
        return img
    return img.resize(size, Image.Resampling.BILINEAR)


def encode_jpeg(img: Image.Image, quality: int = 70) -> bytes:
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=False)
    return buf.getvalue()


def thumbnail(img: Image.Image) -> Image.Image:
    return img.convert("L").resize(THUMB, Image.Resampling.BILINEAR)


def fine_thumbnail(img: Image.Image) -> Image.Image:
    return img.convert("L").resize(FINE, Image.Resampling.BILINEAR)


_STEP = [0] * (FINE_DELTA + 1) + [255] * (255 - FINE_DELTA)


def changed_pixels(a: Image.Image | None, b: Image.Image) -> int:
    """Pixels of two fine thumbnails that differ by more than FINE_DELTA. None -> all."""
    if a is None:
        return b.width * b.height
    return ImageChops.difference(a, b).point(_STEP).histogram()[255]


def diff_score(a: Image.Image | None, b: Image.Image) -> float:
    """Mean absolute difference of two gray thumbnails, 0..255. None -> 255."""
    if a is None:
        return 255.0
    return float(ImageStat.Stat(ImageChops.difference(a, b)).mean[0])


class ChangeGate:
    """Keep a frame when it differs enough from the last kept frame, or when
    `heartbeat_s` has passed so the model never works from a stale view.

    Changed means the mean difference reaches `threshold`, or at least
    `fine_pixels` pixels of the fine thumbnail moved: a small change is still
    a change, and waiting for the screen to react depends on seeing it."""

    def __init__(self, threshold: float = 1.5, heartbeat_s: float = 2.0, fine_pixels: int = FINE_PIXELS):
        self.threshold = threshold
        self.heartbeat_s = heartbeat_s
        self.fine_pixels = fine_pixels
        self.last_thumb: Image.Image | None = None
        self.last_fine: Image.Image | None = None
        self.last_kept_t: float | None = None

    def check(self, img: Image.Image, t: float) -> tuple[bool, bool, float]:
        """Return (keep, changed, score)."""
        th = thumbnail(img)
        fine = fine_thumbnail(img)
        score = diff_score(self.last_thumb, th)
        changed = score >= self.threshold or changed_pixels(self.last_fine, fine) >= self.fine_pixels
        heartbeat = self.last_kept_t is None or (t - self.last_kept_t) >= self.heartbeat_s
        keep = changed or heartbeat
        if keep:
            self.last_thumb = th
            self.last_fine = fine
            self.last_kept_t = t
        return keep, changed, score
