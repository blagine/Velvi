"""In-place screen word locator using Windows built-in WinRT OCR and partial-viewport sequence alignment."""

from __future__ import annotations

import asyncio
from collections import defaultdict
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from difflib import SequenceMatcher
import logging
import math
import re
import time

import numpy as np
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QGuiApplication, QImage

from .text_capture import INPUT, MOUSEINPUT
from .text_segments import TextSegment
from .win_hooks import VELVI_INJECTED_TAG

log = logging.getLogger("velvi.locator")

user32 = ctypes.windll.user32
dwmapi = ctypes.windll.dwmapi

GA_ROOT = 2
DWMWA_EXTENDED_FRAME_BOUNDS = 9
INPUT_MOUSE = 0
MOUSEEVENTF_WHEEL = 0x0800


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.ScreenToClient.restype = wintypes.BOOL
user32.ChildWindowFromPointEx.argtypes = [wintypes.HWND, wintypes.POINT, wintypes.UINT]
user32.ChildWindowFromPointEx.restype = wintypes.HWND
dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

_NORM_RE = re.compile(r"[^a-z0-9]+")


@dataclass
class OcrWord:
    text: str
    norm: str
    rect: QRectF  # Logical desktop coordinates
    phys_rect: tuple[float, float, float, float]  # Physical pixels (x, y, w, h) matching MSLLHOOKSTRUCT.pt
    line_idx: int


@dataclass(frozen=True)
class PassageContext:
    """Small boundary cues from the original OCR lock, kept only for this reading."""
    before: tuple[str, ...]
    after: tuple[str, ...]
    left: float
    width: float
    host_width: float
    columns: dict[tuple[int, int], float]

    def agrees(self, other: "PassageContext") -> bool:
        # Compare outward from the selection. A matching pair next to either
        # boundary survives a clipped line or an OCR error on the other side.
        for old, new in ((self.before, other.before), (self.after, other.after)):
            if old and new and any(
                block.size >= min(2, len(old)) and max(block.a, block.b) <= 1
                for block in SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks()
            ):
                return True
        if self.before or self.after:
            return False
        # Isolated headings have no neighboring words. Require the same
        # horizontal position and size rather than trusting the text alone.
        return abs(self.left - other.left) <= 6 and abs(self.width - other.width) <= 5


@dataclass
class LocateResult:
    word_rects: dict[tuple[int, int], QRectF]
    word_rects_phys: dict[tuple[int, int], tuple[float, float, float, float]]
    min_flat_idx: int | None
    max_flat_idx: int | None
    host_rect: QRectF
    elapsed_ms: float
    context: PassageContext | None = None


def normalize_token(text: str) -> str:
    """Normalize word text for resilient OCR matching (keeps standalone symbols like '&')."""
    s = (text or "").strip().lower()
    alnum = _NORM_RE.sub("", s)
    if alnum:
        return alnum
    # Preserve key standalone symbols (&, +, =, $)
    sym = "".join(ch for ch in s if ch in "&+=$%#@<>")
    return sym


def get_foreground_root_hwnd() -> int:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return 0
    root = user32.GetAncestor(hwnd, GA_ROOT)
    return int(root or hwnd)


def is_window_valid_and_visible(hwnd: int) -> bool:
    if not hwnd:
        return False
    return bool(user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd))


def get_window_logical_rect(hwnd: int) -> tuple[QRectF, float, tuple[float, float]] | None:
    """Return (logical_rect, device_pixel_ratio, (phys_left, phys_top)) for hwnd, clipped to its active QScreen."""
    if not is_window_valid_and_visible(hwnd):
        return None
    rect = _RECT()
    hr = dwmapi.DwmGetWindowAttribute(
        hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
    )
    if hr != 0:
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
    pw = rect.right - rect.left
    ph = rect.bottom - rect.top
    if pw < 40 or ph < 40:
        return None

    # Find QScreen whose physical geometry best contains window center
    pcx = rect.left + pw / 2.0
    pcy = rect.top + ph / 2.0
    chosen = QGuiApplication.primaryScreen()
    best_dist = float("inf")
    for s in QGuiApplication.screens():
        sg = s.geometry()
        dpr = float(s.devicePixelRatio() or 1.0)
        left_p = sg.x()
        top_p = sg.y()
        right_p = left_p + sg.width() * dpr
        bottom_p = top_p + sg.height() * dpr
        if left_p <= pcx <= right_p and top_p <= pcy <= bottom_p:
            chosen = s
            break
        dx = max(left_p - pcx, 0.0, pcx - right_p)
        dy = max(top_p - pcy, 0.0, pcy - bottom_p)
        d = math.hypot(dx, dy)
        if d < best_dist:
            best_dist = d
            chosen = s

    dpr = float(chosen.devicePixelRatio() or 1.0)
    sg = chosen.geometry()
    # Windows keeps monitor origins in native pixels even when Qt scales their sizes.
    lx = sg.x() + (rect.left - sg.x()) / dpr
    ly = sg.y() + (rect.top - sg.y()) / dpr
    lr = lx + pw / dpr
    lb = ly + ph / dpr
    # Clip to screen bounds so off-monitor overhang doesn't break grabWindow
    cx0 = max(float(sg.left()), lx)
    cy0 = max(float(sg.top()), ly)
    cx1 = min(float(sg.right() + 1), lr)
    cy1 = min(float(sg.bottom() + 1), lb)
    if cx1 - cx0 < 30 or cy1 - cy0 < 30:
        return None
    return QRectF(cx0, cy0, cx1 - cx0, cy1 - cy0), dpr, (max(rect.left, sg.x()), max(rect.top, sg.y()))


def capture_window_image(hwnd: int) -> tuple[bytes, int, int, QRectF, float, tuple[float, float]] | None:
    """Grab window pixels on the Qt main thread (~5 ms). Returns (bgra_bytes, w, h, host_rect, dpr, phys_origin)."""
    info = get_window_logical_rect(hwnd)
    if info is None:
        return None
    host_rect, dpr, phys_origin = info
    center = host_rect.center().toPoint()
    screen = QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()
    sg = screen.geometry()
    rx = int(round(host_rect.x() - sg.x()))
    ry = int(round(host_rect.y() - sg.y()))
    rw = int(round(host_rect.width()))
    rh = int(round(host_rect.height()))
    if rw < 30 or rh < 30:
        return None

    pm = screen.grabWindow(0, rx, ry, rw, rh)
    if pm.isNull():
        return None
    img = pm.toImage().convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    raw = bytes(img.constBits())
    actual_dpr = img.width() / max(1.0, host_rect.width())
    return raw, img.width(), img.height(), host_rect, actual_dpr, phys_origin


_OCR_ENGINE = None


def _get_ocr_engine():
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from winrt.windows.media.ocr import OcrEngine

        _OCR_ENGINE = OcrEngine.try_create_from_user_profile_languages()
        if _OCR_ENGINE is None:
            raise RuntimeError("Windows OCR language pack is unavailable on this system.")
    return _OCR_ENGINE


def _improve_selection_contrast(raw: bytes, width: int, height: int) -> bytes:
    """Keep white glyphs legible against saturated blue Windows selections."""
    pixels = np.frombuffer(raw, np.uint8).reshape(height, width, 4)

    def dark_blue(image):
        blue, green, red = (image[:, :, i] for i in range(3))
        return (red < 125) & (blue > green) & (blue > red.astype(np.int16) + 35)

    # Avoid a full-frame copy on pages without a blue selection. Light blue
    # selections with dark text already have good contrast and stay untouched.
    if np.count_nonzero(dark_blue(pixels[::8, ::8])) < 8:
        return raw
    mask = dark_blue(pixels)
    adjusted = pixels.copy()
    for channel in (0, 1):
        np.copyto(adjusted[:, :, channel], pixels[:, :, 2], where=mask)
    return adjusted.tobytes()


def ocr_image_to_words(
    raw_bgra: bytes,
    img_w: int,
    img_h: int,
    host_rect: QRectF,
    dpr: float,
    phys_origin: tuple[float, float] | None = None,
) -> list[OcrWord]:
    """Run Windows built-in WinRT OCR on BGRA8 bytes and map boxes into logical & physical desktop coordinates."""
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.storage.streams import DataWriter

    engine = _get_ocr_engine()
    scale = dpr if dpr > 0.1 else 1.0
    if phys_origin is None:
        phys_origin = (host_rect.x() * scale, host_rect.y() * scale)

    async def _run():
        writer = DataWriter()
        writer.write_bytes(_improve_selection_contrast(raw_bgra, img_w, img_h))
        buf = writer.detach_buffer()
        sb = SoftwareBitmap.create_copy_from_buffer(
            buf,
            BitmapPixelFormat.BGRA8,
            int(img_w),
            int(img_h),
            BitmapAlphaMode.PREMULTIPLIED,
        )
        return await engine.recognize_async(sb)

    result = asyncio.run(_run())
    words: list[OcrWord] = []
    ox = host_rect.x()
    oy = host_rect.y()
    px0, py0 = phys_origin
    for line_idx, line in enumerate(result.lines):
        for w in line.words:
            br = w.bounding_rect
            norm = normalize_token(w.text)
            if not norm:
                continue
            words.append(
                OcrWord(
                    text=w.text,
                    norm=norm,
                    rect=QRectF(ox + br.x / scale, oy + br.y / scale, br.width / scale, br.height / scale),
                    phys_rect=(px0 + br.x, py0 + br.y, float(br.width), float(br.height)),
                    line_idx=line_idx,
                )
            )
    return words


def _tokens_match(a: str, b: str) -> float:
    """Return match score in [0, 1] (0 means mismatch)."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a) >= 3 and len(b) >= 3:
        if a.startswith(b) or b.startswith(a):
            ratio = min(len(a), len(b)) / float(max(len(a), len(b)))
            if ratio >= 0.72:
                return ratio * 0.92
        r = SequenceMatcher(None, a, b).ratio()
        if r >= 0.78:
            return r * 0.9
    return 0.0


def align_segments_to_ocr_words(
    segments: list[TextSegment],
    ocr_words: list[OcrWord],
    host_rect: QRectF,
    *,
    cursor_hint: QPointF | None = None,
    expected_flat_idx: int | None = None,
    original: PassageContext | None = None,
    elapsed_ms: float = 0.0,
) -> LocateResult:
    """Align full/partial passage segments onto visible OCR word rects using seed-and-extend."""
    flat: list[tuple[int, int, int, str]] = []
    source_index = 0
    for seg in segments:
        for wi, w in enumerate(seg.words):
            norm = normalize_token(w.text)
            if norm:
                flat.append((source_index, seg.index, wi, norm))
            source_index += 1

    if not flat or not ocr_words:
        return LocateResult({}, {}, None, None, host_rect, elapsed_ms)

    inv: dict[str, list[int]] = defaultdict(list)
    for oi, ow in enumerate(ocr_words):
        inv[ow.norm].append(oi)

    # Vote on exact diagonals so even adjacent copies of a short phrase
    # can compete independently. fi is the compact index into flat, not
    # the original display index (which also counts skipped punctuation).
    votes: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for fi, (_, _, _, norm) in enumerate(flat):
        matches = inv.get(norm, [])
        if len(matches) > 12 and len(flat) > 12:
            continue
        for oi in matches:
            votes[oi - fi].append((fi, oi))

    candidate_anchors: list[tuple[float, int, int]] = []
    for diagonal, pairs in votes.items():
        seed_fi, seed_oi = pairs[len(pairs) // 2]
        # Neighboring diagonals support the anchor when OCR dropped a token.
        score = len(pairs) + 0.25 * sum(len(votes.get(diagonal + d, ())) for d in (-2, -1, 1, 2))
        if cursor_hint is not None:
            rect = ocr_words[seed_oi].rect
            score += 1 / (1 + (rect.center() - cursor_hint).manhattanLength() / 100)
        if expected_flat_idx is not None:
            distance = abs(flat[seed_fi][0] - expected_flat_idx)
            score += 1 / (1 + distance)
        candidate_anchors.append((score, seed_fi, seed_oi))

    candidate_anchors.sort(key=lambda x: x[0], reverse=True)

    # 2. Extend top few anchors both forward and backward with small gap tolerance
    best_mapping: dict[tuple[int, int], QRectF] = {}
    best_phys: dict[tuple[int, int], tuple[float, float, float, float]] = {}
    best_flat_indices: list[int] = []
    best_context = None
    best_score = -1.0

    for _cand_score, seed_fi, seed_oi in candidate_anchors[:6]:
        mapping, phys_map, flat_idxs, score, spans = _extend_anchor(flat, ocr_words, seed_fi, seed_oi)
        if not spans:
            continue
        # Count an ordered local run, never the sum of isolated words that
        # the fuzzy extension happened to find across unrelated sentences.
        needed = min(len(flat), 5)
        if len(flat) <= 4 and original is None:
            needed = min(len(flat), 2)
        columns = {key: rect.left() - host_rect.left() for key, rect in mapping.items()}
        if original is not None and abs(original.host_width - host_rect.width()) < 4:
            common = columns.keys() & original.columns.keys()
            aligned = sum(abs(columns[k] - original.columns[k]) <= 6 for k in common)
            # Vertical scrolling preserves word columns. A short, clipped run
            # in the original layout can be reacquired. A copy elsewhere in
            # the same window needs more text to outweigh conflicting positions.
            if len(flat) > 6 and len(common) >= 3:
                if aligned >= 3 and aligned * 2 > len(common):
                    needed = 3
                elif len(mapping) < 6:
                    continue
            score += 2 * aligned / max(1, len(mapping))
        if not _supported_run(spans, needed):
            continue
        start, end = spans[0][1], spans[-1][2]
        first_rect = ocr_words[start].rect
        context = PassageContext(
            tuple(w.norm for w in reversed(ocr_words[max(0, start - 6):start])),
            tuple(w.norm for w in ocr_words[end + 1:end + 7]),
            first_rect.left() - host_rect.left(), first_rect.width(), host_rect.width(), columns,
        )
        if original is not None and len(flat) <= 6:
            if not original.agrees(context):
                continue
            score += 1.0 / (1.0 + abs(original.left - context.left) / 12)
        if cursor_hint is not None and flat_idxs:
            distance = min((r.center() - cursor_hint).manhattanLength() for r in mapping.values())
            score += 0.8 / (1.0 + distance / 80.0)
        if expected_flat_idx is not None and flat_idxs:
            distance = min(abs(i - expected_flat_idx) for i in flat_idxs)
            score += 0.6 / (1.0 + distance)
        if score > best_score:
            best_score = score
            best_mapping = mapping
            best_context = context
            best_phys = phys_map
            best_flat_indices = flat_idxs

    if not best_mapping:
        return LocateResult({}, {}, None, None, host_rect, elapsed_ms)

    return LocateResult(
        word_rects=best_mapping,
        word_rects_phys=best_phys,
        min_flat_idx=min(best_flat_indices) if best_flat_indices else None,
        max_flat_idx=max(best_flat_indices) if best_flat_indices else None,
        host_rect=host_rect,
        elapsed_ms=elapsed_ms,
        context=best_context,
    )


def _supported_run(spans: list[tuple[int, int, int, bool]], needed: int) -> bool:
    """Require consecutive evidence on both the selected text and the screen."""
    for i in range(len(spans) - needed + 1):
        run = spans[i:i + needed]
        holes = sum(b[0] - a[0] - 1 + b[1] - a[2] - 1 for a, b in zip(run, run[1:]))
        fuzzy = sum(not item[3] for item in run)
        if holes + fuzzy <= (1 if needed >= 4 else 0):
            return True
    return False


def _extend_anchor(
    flat: list[tuple[int, int, int, str]],
    ocr_words: list[OcrWord],
    seed_fi: int,
    seed_oi: int,
) -> tuple[
    dict[tuple[int, int], QRectF],
    dict[tuple[int, int], tuple[float, float, float, float]],
    list[int],
    float,
    list[tuple[int, int, int, bool]],
]:
    """Expand bidirectionally from (seed_fi, seed_oi), merging split OCR tokens when appropriate."""
    n_f = len(flat)
    n_o = len(ocr_words)
    matched: dict[int, tuple[QRectF, tuple[float, float, float, float]]] = {}
    spans = []
    total_score = 0.0

    def _union_phys(
        a: tuple[float, float, float, float],
        b: tuple[float, float, float, float],
    ) -> tuple[float, float, float, float]:
        x0 = min(a[0], b[0])
        y0 = min(a[1], b[1])
        x1 = max(a[0] + a[2], b[0] + b[2])
        y1 = max(a[1] + a[3], b[1] + b[3])
        return (x0, y0, x1 - x0, y1 - y0)

    def _walk(step: int) -> None:
        nonlocal total_score
        fi = seed_fi if step > 0 else seed_fi - 1
        oi = seed_oi if step > 0 else seed_oi - 1
        misses = 0
        while 0 <= fi < n_f and 0 <= oi < n_o and misses <= 4:
            _, _si, _wi, fnorm = flat[fi]
            best_m = 0.0
            best_span: tuple[int, int] | None = None
            for d_o in range(0, 4):
                cand_oi = oi + step * d_o
                if not (0 <= cand_oi < n_o):
                    break
                ow = ocr_words[cand_oi]
                # A fuzzy match several words away is rarely the selected word.
                m = _tokens_match(fnorm, ow.norm) if d_o == 0 or ow.norm == fnorm else 0.0
                if m > best_m:
                    best_m = m
                    best_span = (cand_oi, cand_oi)
                nxt_oi = cand_oi + step
                if 0 <= nxt_oi < n_o and ocr_words[nxt_oi].line_idx == ow.line_idx:
                    merged = (ow.norm + ocr_words[nxt_oi].norm) if step > 0 else (ocr_words[nxt_oi].norm + ow.norm)
                    mm = float(fnorm == merged)
                    if mm > best_m + 0.05:
                        best_m = mm
                        best_span = (min(cand_oi, nxt_oi), max(cand_oi, nxt_oi))
                if best_m >= 0.99:
                    break

            if best_span is not None and best_m >= 0.72:
                i0, i1 = best_span
                rect = QRectF(ocr_words[i0].rect)
                phys = ocr_words[i0].phys_rect
                if i1 != i0:
                    rect = rect.united(ocr_words[i1].rect)
                    phys = _union_phys(phys, ocr_words[i1].phys_rect)
                neighbor = matched.get(fi - step * (misses + 1))
                if neighbor is not None:
                    prev = neighbor[0]
                    line = max(prev.height(), rect.height(), 1)
                    dy = step * (rect.center().y() - prev.center().y())
                    if dy < -line or dy > 5 * line:
                        break
                    if abs(dy) < line * 0.5 and step * (rect.left() - prev.left()) < -line:
                        break
                matched[fi] = (rect, phys)
                spans.append((fi, i0, i1, best_m == 1.0))
                total_score += best_m
                oi = (i1 + 1) if step > 0 else (i0 - 1)
                fi += step
                misses = 0
                continue

            fi += step
            misses += 1

    _walk(+1)
    _walk(-1)

    word_rects: dict[tuple[int, int], QRectF] = {}
    word_phys: dict[tuple[int, int], tuple[float, float, float, float]] = {}
    flat_idxs: list[int] = []
    for fi, (rect, phys) in matched.items():
        _, si, wi, _ = flat[fi]
        word_rects[(si, wi)] = rect
        word_phys[(si, wi)] = phys
        flat_idxs.append(flat[fi][0])
    return word_rects, word_phys, flat_idxs, total_score, sorted(spans)


def locate_segments_in_image(
    segments: list[TextSegment],
    raw_bgra: bytes,
    img_w: int,
    img_h: int,
    host_rect: QRectF,
    dpr: float,
    *,
    phys_origin: tuple[float, float] | None = None,
    cursor_hint: QPointF | None = None,
    expected_flat_idx: int | None = None,
    original: PassageContext | None = None,
) -> LocateResult:
    """End-to-end OCR + sequence alignment worker (safe to run on a background thread)."""
    t0 = time.perf_counter()
    ocr_words = ocr_image_to_words(raw_bgra, img_w, img_h, host_rect, dpr, phys_origin=phys_origin)
    res = align_segments_to_ocr_words(
        segments,
        ocr_words,
        host_rect,
        cursor_hint=cursor_hint,
        expected_flat_idx=expected_flat_idx,
        original=original,
    )
    res.elapsed_ms = (time.perf_counter() - t0) * 1000.0
    log.debug(
        "Located %d/%d words in %.1f ms (ocr=%d words, flat=[%s..%s])",
        len(res.word_rects),
        sum(len(s.words) for s in segments),
        res.elapsed_ms,
        len(ocr_words),
        res.min_flat_idx,
        res.max_flat_idx,
    )
    return res


def _reading_pane(hwnd: int, point: wintypes.POINT) -> int:
    # Descend from the host, bypassing Velvi's transparent top-level overlay.
    for _ in range(16):
        client = wintypes.POINT(point.x, point.y)
        if not user32.ScreenToClient(hwnd, ctypes.byref(client)):
            return 0
        child = user32.ChildWindowFromPointEx(hwnd, client, 7)  # visible, enabled, opaque
        if not child or child == hwnd:
            break
        hwnd = child
    return hwnd


def scroll_dragging() -> bool:
    return bool(user32.GetAsyncKeyState(1) & 0x8000)


def scroll_input_busy() -> bool:
    """Keep wheel delivery out of drags, zoom shortcuts and horizontal scroll."""
    return any(user32.GetAsyncKeyState(key) & 0x8000 for key in (1, 2, 4, 16, 17, 18))


def send_smooth_scroll(hwnd: int, host_rect: QRectF, delta_wheel: int, cursor_logical: QPointF,
                       target: QPointF | None = None, native: bool = False) -> bool:
    """Route a wheel message to the reading pane without moving the system pointer."""
    if get_foreground_root_hwnd() != hwnd:
        return False
    if scroll_input_busy():
        return False
    if target is not None:
        info = get_window_logical_rect(hwnd)
        if not info or info[0] != host_rect or not host_rect.contains(target):
            return False
        _, scale, (left, top) = info
        x = round(left + (target.x() - host_rect.left()) * scale)
        y = round(top + (target.y() - host_rect.top()) * scale)
        pane = _reading_pane(hwnd, wintypes.POINT(x, y))
        if not pane or user32.GetAncestor(pane, GA_ROOT) != hwnd:
            return False
        # Some controls only respond to real wheel input. Only use it on a
        # retry when the pointer still hits this pane in the foreground app.
        pointer = wintypes.POINT()
        if not (native and host_rect.contains(cursor_logical) and user32.GetCursorPos(ctypes.byref(pointer))
                and user32.WindowFromPoint(pointer) == pane):
            position = ((y & 0xffff) << 16) | (x & 0xffff)
            return bool(user32.PostMessageW(pane, 0x020A, (delta_wheel & 0xffff) << 16, position))
    if not host_rect.contains(cursor_logical):
        return False
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = MOUSEINPUT(
        dx=0,
        dy=0,
        mouseData=ctypes.c_uint32(delta_wheel).value,
        dwFlags=MOUSEEVENTF_WHEEL,
        time=0,
        dwExtraInfo=VELVI_INJECTED_TAG,
    )
    sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    return sent == 1
