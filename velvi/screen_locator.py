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

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QGuiApplication, QImage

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


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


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
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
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


@dataclass
class LocateResult:
    word_rects: dict[tuple[int, int], QRectF]
    word_rects_phys: dict[tuple[int, int], tuple[float, float, float, float]]
    min_flat_idx: int | None
    max_flat_idx: int | None
    host_rect: QRectF
    elapsed_ms: float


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
        left_p = sg.x() * dpr
        top_p = sg.y() * dpr
        right_p = (sg.x() + sg.width()) * dpr
        bottom_p = (sg.y() + sg.height()) * dpr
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
    lx = rect.left / dpr
    ly = rect.top / dpr
    lr = rect.right / dpr
    lb = rect.bottom / dpr
    # Clip to screen bounds so off-monitor overhang doesn't break grabWindow
    cx0 = max(float(sg.left()), lx)
    cy0 = max(float(sg.top()), ly)
    cx1 = min(float(sg.right() + 1), lr)
    cy1 = min(float(sg.bottom() + 1), lb)
    if cx1 - cx0 < 30 or cy1 - cy0 < 30:
        return None
    return QRectF(cx0, cy0, cx1 - cx0, cy1 - cy0), dpr, (cx0 * dpr, cy0 * dpr)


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
        writer.write_bytes(raw_bgra)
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
    elapsed_ms: float = 0.0,
) -> LocateResult:
    """Align full/partial passage segments onto visible OCR word rects using seed-and-extend."""
    flat: list[tuple[int, int, int, str]] = []
    for seg in segments:
        for wi, w in enumerate(seg.words):
            norm = normalize_token(w.text)
            if norm:
                flat.append((len(flat), seg.index, wi, norm))

    if not flat or not ocr_words:
        return LocateResult({}, {}, None, None, host_rect, elapsed_ms)

    inv: dict[str, list[int]] = defaultdict(list)
    for oi, ow in enumerate(ocr_words):
        inv[ow.norm].append(oi)

    # 1. Diagonal band voting: d = oi - fi (grouped in bins of width 4)
    bin_votes: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for fi, _si, _wi, fnorm in flat:
        matches = inv.get(fnorm)
        if not matches:
            continue
        # Avoid flooding votes on super-common single words like "the"
        if len(matches) > 12:
            continue
        for oi in matches:
            b = (oi - fi) // 4
            bin_votes[b].append((fi, oi))

    # Also allow nearby exact matches if nothing passed the common-word filter
    if not bin_votes:
        for fi, _si, _wi, fnorm in flat:
            for oi in inv.get(fnorm, []):
                b = (oi - fi) // 4
                bin_votes[b].append((fi, oi))

    if not bin_votes:
        return LocateResult({}, {}, None, None, host_rect, elapsed_ms)

    # Merge adjacent diagonal bins into candidate clusters
    sorted_bins = sorted(bin_votes.items(), key=lambda kv: len(kv[1]), reverse=True)[:10]
    candidate_anchors: list[tuple[float, int, int]] = []

    for b, pairs in sorted_bins:
        # Take median pair inside bin and neighboring bins
        merged = list(pairs)
        for nb in (b - 1, b + 1):
            if nb in bin_votes:
                merged.extend(bin_votes[nb])
        unique_fi = {fi for fi, _ in merged}
        unique_oi = {oi for _, oi in merged}
        if not unique_fi:
            continue
        # Pick representative anchor pair near middle
        merged.sort(key=lambda p: p[0])
        seed_fi, seed_oi = merged[len(merged) // 2]

        # Score: prioritize unique token hits, softly break ties by cursor_hint / expected_flat_idx
        score = float(min(len(unique_fi), len(unique_oi)))
        if cursor_hint is not None:
            rect = ocr_words[seed_oi].rect
            dist = math.hypot(rect.center().x() - cursor_hint.x(), rect.center().y() - cursor_hint.y())
            score += max(0.0, 2.2 - dist / 260.0)
        if expected_flat_idx is not None:
            fdist = abs(seed_fi - expected_flat_idx)
            score += max(0.0, 1.5 - fdist / 40.0)
        candidate_anchors.append((score, seed_fi, seed_oi))

    candidate_anchors.sort(key=lambda x: x[0], reverse=True)

    # 2. Extend top few anchors both forward and backward with small gap tolerance
    best_mapping: dict[tuple[int, int], QRectF] = {}
    best_phys: dict[tuple[int, int], tuple[float, float, float, float]] = {}
    best_flat_indices: list[int] = []
    best_score = -1.0

    for _cand_score, seed_fi, seed_oi in candidate_anchors[:4]:
        mapping, phys_map, flat_idxs, score = _extend_anchor(flat, ocr_words, seed_fi, seed_oi)
        if cursor_hint is not None and flat_idxs:
            mid_rect = next(iter(mapping.values()))
            dist = math.hypot(mid_rect.center().x() - cursor_hint.x(), mid_rect.center().y() - cursor_hint.y())
            score += max(0.0, 1.8 - dist / 320.0)
        if score > best_score:
            best_score = score
            best_mapping = mapping
            best_phys = phys_map
            best_flat_indices = flat_idxs

    # 3. Confidence guard: prevent ghost boxes when user scrolled away to unrelated text
    min_required = 1 if len(flat) == 1 else (2 if len(flat) <= 4 else max(2, min(4, int(len(flat) * 0.15))))
    if len(best_mapping) < min_required:
        return LocateResult({}, {}, None, None, host_rect, elapsed_ms)

    return LocateResult(
        word_rects=best_mapping,
        word_rects_phys=best_phys,
        min_flat_idx=min(best_flat_indices) if best_flat_indices else None,
        max_flat_idx=max(best_flat_indices) if best_flat_indices else None,
        host_rect=host_rect,
        elapsed_ms=elapsed_ms,
    )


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
]:
    """Expand bidirectionally from (seed_fi, seed_oi), merging split OCR tokens when appropriate."""
    n_f = len(flat)
    n_o = len(ocr_words)
    matched: dict[int, tuple[QRectF, tuple[float, float, float, float]]] = {}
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
                m = _tokens_match(fnorm, ow.norm)
                if m > best_m:
                    best_m = m
                    best_span = (cand_oi, cand_oi)
                nxt_oi = cand_oi + step
                if 0 <= nxt_oi < n_o and ocr_words[nxt_oi].line_idx == ow.line_idx:
                    merged = (ow.norm + ocr_words[nxt_oi].norm) if step > 0 else (ocr_words[nxt_oi].norm + ow.norm)
                    mm = _tokens_match(fnorm, merged)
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
                matched[fi] = (rect, phys)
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
        flat_idxs.append(fi)
    return word_rects, word_phys, flat_idxs, total_score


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
) -> LocateResult:
    """End-to-end OCR + sequence alignment worker (safe to run on a background thread)."""
    t0 = time.perf_counter()
    ocr_words = ocr_image_to_words(raw_bgra, img_w, img_h, host_rect, dpr, phys_origin=phys_origin)
    dt_ms = (time.perf_counter() - t0) * 1000.0
    res = align_segments_to_ocr_words(
        segments,
        ocr_words,
        host_rect,
        cursor_hint=cursor_hint,
        expected_flat_idx=expected_flat_idx,
        elapsed_ms=dt_ms,
    )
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


def send_smooth_scroll(hwnd: int, host_rect: QRectF, delta_wheel: int, cursor_logical: QPointF) -> bool:
    """Send tagged mouse-wheel event ONLY when host is foreground and cursor is already over host."""
    if get_foreground_root_hwnd() != hwnd:
        return False
    if not host_rect.contains(cursor_logical):
        return False
    inp = _INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = _MOUSEINPUT(
        dx=0,
        dy=0,
        mouseData=ctypes.c_uint32(delta_wheel).value,
        dwFlags=MOUSEEVENTF_WHEEL,
        time=0,
        dwExtraInfo=VELVI_INJECTED_TAG,
    )
    sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
    return sent == 1
