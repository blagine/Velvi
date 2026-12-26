"""Track vertical movement between full OCR passes using a few word images."""

from __future__ import annotations

from collections import Counter

import numpy as np

from .screen_locator import LocateResult


class ScrollTracker:
    """Keep sparse glyph samples, not screenshots. All offsets are from the OCR frame."""

    def __init__(self, result: LocateResult, capture):
        raw, width, height, _, self.scale, (left, top) = capture
        self.result = result
        self.size = (width, height)
        self.offset = 0
        self.samples = []
        pixels = np.frombuffer(raw, np.uint8).reshape(height, width, 4)[:, :, 1]
        boxes = sorted(result.word_rects_phys.values(), key=lambda r: r[1])
        # Spread anchors around the selected passage so partial clipping,
        # a moving highlight or a floating control cannot dominate the match.
        if not boxes:
            return
        for group in np.array_split(np.asarray(boxes), min(len(boxes), 9)):
            x, y, w, h = max(group, key=lambda r: r[2])
            if w < 5 or h < 4:
                continue
            xs = np.linspace(x - left, x - left + w - 1, 12).astype(int)
            ys = np.linspace(y - top, y - top + h - 1, 6).astype(int)
            if xs[0] < 0 or ys[0] < 0 or xs[-1] >= width or ys[-1] >= height:
                continue
            xs, ys = np.tile(xs, 6), np.repeat(ys, 12)
            pattern = pixels[ys, xs].astype(np.float32)
            pattern -= pattern.mean()
            if pattern.std() > 8:
                self.samples.append((xs, ys, pattern / np.linalg.norm(pattern)))

    def measure(self, capture) -> int | None:
        """Return consensus movement in physical pixels, or None on reflow/lost text."""
        raw, width, height, host, _, _ = capture
        if self.size != (width, height) or host != self.result.host_rect:
            return None
        pixels = np.frombuffer(raw, np.uint8).reshape(height, width, 4)[:, :, 1]
        votes = Counter()
        needed = min(2, len(self.samples))
        for xs, ys, pattern in self.samples:
            # Centered correlation tolerates selection tint and the translucent overlay.
            if 0 <= ys[0] + self.offset and ys[-1] + self.offset < height:
                current = pixels[ys + self.offset, xs].astype(np.float32)
                current -= current.mean()
                if current @ pattern > 0.90 * np.linalg.norm(current):
                    votes[self.offset] += 1
                    continue
            rows = np.arange(-ys[0], height - ys[-1])
            patches = pixels[ys + rows[:, None], xs].astype(np.float32)
            patches -= patches.mean(axis=1, keepdims=True)
            scores = np.einsum("ij,j->i", patches, pattern) / np.maximum(1, np.linalg.norm(patches, axis=1))
            best = int(np.argmax(scores))
            if scores[best] > 0.82:
                votes[int(rows[best])] += 1
        if not votes:
            return None
        dy, count = votes.most_common(1)[0]
        if count < needed or count * 2 <= votes.total():
            return None
        return dy

    def translated(self, dy: int) -> LocateResult:
        """Apply the same displacement to the painted highlight and click targets."""
        self.offset = dy
        base = self.result
        rects, physical = {}, {}
        for key, rect in base.word_rects.items():
            moved = rect.translated(0, dy / self.scale)
            if base.host_rect.contains(moved):
                rects[key] = moved
                x, y, w, h = base.word_rects_phys[key]
                physical[key] = (x, y + dy, w, h)
        return LocateResult(rects, physical, base.min_flat_idx, base.max_flat_idx, base.host_rect, 0)
