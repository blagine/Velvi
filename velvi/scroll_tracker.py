"""Track vertical movement between full OCR passes using a few word images."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from statistics import median

import numpy as np
from PySide6.QtCore import QPointF

from .screen_locator import LocateResult


@dataclass
class WheelGlide:
    """An eased, signed wheel displacement integrated on the player's frame clock."""

    total: int
    start: float
    recovering: bool
    native: bool
    whole_ticks: bool
    delivered: int = 0
    prior: int = 0
    next_sample: float = 0.0
    last_shift: int | None = None

    def advance(self, now: float) -> int:
        # Round the cumulative position, not each frame. Even short gestures
        # and irregular frame intervals deliver exactly the requested total.
        duration = min(1.15, 0.14 + abs(self.total) / 2100)
        t = max(0.0, min(1.0, (now - self.start) / duration))
        progress = t * t * (3 - 2 * t)
        unit = 120 if self.whole_ticks else 1
        position = self.total if t >= 1 else round(self.total * progress / unit) * unit
        return position - self.delivered

    def finish_centering(self, now: float, shift: float, remaining: float) -> bool:
        """Continue the same gesture once if the host moved less than expected."""
        if (self.prior or self.whole_ticks or self.recovering or self.delivered * shift <= 0
                or abs(shift) < 24 or remaining * shift <= 0 or abs(remaining) < 16):
            return False
        # Leave room for the fractional line many hosts keep internally.
        extra = round(self.delivered * 0.82 * min(1.0, remaining / shift))
        if not extra:
            return False
        self.prior = self.delivered
        self.total = extra
        self.delivered = 0
        self.start = now
        return True


class PageFollow:
    """Learn a host's wheel distance from consecutive, stable OCR frames."""

    def __init__(self):
        self.anchor: QPointF | None = None
        self.pixels_per_tick = 100.0
        self.whole_ticks = False
        self.last_delta = 0
        self.last_target_y: float | None = None
        self.return_delta = 0
        self.recovery_steps = 0

    def manual(self, wheel: int) -> None:
        # Keep a bounded route back if no selected words remain visible.
        self.last_delta = 0
        self.return_delta = max(-4800, min(4800, self.return_delta - wheel))
        self.recovery_steps = 0

    def observe(self, mapping, previous) -> bool:
        self.return_delta = self.recovery_steps = 0
        if not previous or not self.last_delta:
            return True
        common = previous.keys() & mapping.keys()
        if not common:
            return True
        shift = median(mapping[k].center().y() - previous[k].center().y() for k in common)
        if abs(shift) < 4:
            self.whole_ticks = True
            return False
        if shift * self.last_delta > 0:
            measured = abs(shift * 120 / self.last_delta)
            if measured > self.pixels_per_tick * 1.8 and abs(self.last_delta) < 120:
                self.whole_ticks = True
                measured = abs(shift)
            self.pixels_per_tick = max(16.0, min(600.0, measured))
        return True

    def plan(self, host, mapping, key, flat, first, last) -> int:
        if not mapping:
            if self.anchor is None or not self.return_delta or self.recovery_steps >= 20:
                return 0
            # Undo a continuous gesture in one glide. Long estimated jumps
            # (e.g. scrollbar drags) get a checkpoint before going further.
            amount = min(1440, abs(self.return_delta))
            if self.whole_ticks:
                amount = max(1, round(amount / 120)) * 120
            return (1 if self.return_delta > 0 else -1) * amount
        rect = mapping.get(key)
        if rect is None and flat is not None and first is not None and last is not None and first <= flat <= last:
            # An OCR miss inside a line can still use a neighbor for scrolling.
            # Do not invent a highlight or a click target for the missing word.
            rect = next((mapping[(key[0], key[1] + offset)] for offset in (-1, 1, -2, 2)
                         if (key[0], key[1] + offset) in mapping), None)
        estimated = rect is None
        if estimated:
            if flat is None or first is None or last is None or first <= flat <= last:
                return 0
            up = flat < first
            edge = (min if up else max)(mapping.values(), key=lambda r: r.center().y())
            self.anchor = edge.center()
            # Use the visible text's line density to estimate the missing
            # word's location, instead of searching one notch at a time.
            ys = [r.center().y() for r in mapping.values()]
            pitch = max(edge.height() * 1.4, 12)
            words_per_line = max(1, len(mapping) / (1 + (max(ys) - min(ys)) / pitch))
            gap = first - flat if up else flat - last
            missing = min(host.height() * 0.45, max(1, gap / words_per_line) * pitch)
            distance = host.center().y() - self.anchor.y()
            distance = max(pitch, distance + missing) if up else min(-pitch, distance - missing)
            rect = edge
        else:
            self.anchor = rect.center()
            distance = host.center().y() - self.anchor.y()
        # Avoid bouncing across the midpoint on hosts that snap to whole lines.
        tolerance = max(14.0, rect.height() * 0.85)
        if self.whole_ticks:
            tolerance = max(tolerance, self.pixels_per_tick * 0.52)
        if not estimated and abs(distance) <= tolerance:
            return 0
        amount = abs(distance) / self.pixels_per_tick
        delta = max(1, round(amount)) * 120 if self.whole_ticks else max(20, round(amount * 120))
        return (1 if distance > 0 else -1) * min(960, delta)

    def sent(self, delta: int, recovering: bool) -> None:
        self.last_delta = delta
        self.last_target_y = self.anchor.y() if self.anchor is not None else None
        if recovering:
            self.recovery_steps += 1
            remaining = max(0, abs(self.return_delta) - abs(delta))
            self.return_delta = remaining if delta > 0 else -remaining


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
