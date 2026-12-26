"""The Pulse mark, shared by the Settings mascot and Windows icons."""

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer


# Eight cubic arcs in a 100-unit square. The little rounded tips alternate
# with long, concave sides. Matching each arc to the circle keeps it one shape.
_STAR = (
    (56, 28),
    (58, 24, 61, 25, 61, 29),
    (60, 42, 62, 44, 73, 47),
    (76.33, 48.33, 76.33, 50, 73, 52),
    (61, 55, 58, 59, 53, 70),
    (51, 74, 49.33, 74.33, 48, 71),
    (48, 58, 45, 54, 33, 51),
    (29.67, 49.67, 29.67, 48, 33, 46),
    (46, 44, 49, 41, 56, 28),
)


def _circle():
    # Use short arcs for the tips, so they stay round as they emerge.
    angles = [math.radians(a) for a in (-88, -74, -5, 9, 88, 102, 173, 187, 272)]
    radius = 14
    def point(angle, tangent=0):
        c, s = math.cos(angle), math.sin(angle)
        return 50 + radius * (c - s * tangent), 50 + radius * (s + c * tangent)

    yield point(angles[0])
    for a, b in zip(angles, angles[1:]):
        k = 4 / 3 * math.tan((b - a) / 4)
        yield (*point(a, k), *point(b, -k), *point(b))


_CIRCLE = tuple(_circle())


def pupil_path(star):
    path = QPainterPath()
    for i, (circle, tip) in enumerate(zip(_CIRCLE, _STAR)):
        coords = [a + star * (b - a) for a, b in zip(circle, tip)]
        if i:
            path.cubicTo(*coords)
        else:
            path.moveTo(*coords)
    path.closeSubpath()
    return path


BUSY = ("loading", "preparing", "buffering")
_INK = QColor("#004d8b")


# Custom lettering in 100-unit cap heights. The dot uses the eye's own outline.
def wordmark_renderer(light=False):
    color = "#13192c" if light else "#f4f7ff"
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="-10 -20 340 140">
    <g fill="{color}" fill-rule="evenodd">
    <path transform="translate(0 0)" d="M0 11 C-1 -4 22 -5 24 9 C27 32 33 58 44 78 C57 60 68 34 71 11 C73 -6 96 -3 94 13 C91 40 74 75 55 95 Q49 102 41 102 Q32 102 28 95 C13 71 3 39 0 11 Z"/>
    <path transform="translate(84 0)" d="M21 72 C26 86 44 86 56 79 C66 73 74 86 66 93 C47 109 0 106 0 67 C0 43 16 25 41 25 C60 25 73 35 73 50 C73 67 56 75 21 72 Z M21 59 C46 61 53 57 53 50 C53 45 48 41 41 41 C31 41 24 48 21 59 Z"/>
    <path transform="translate(166 0)" d="M4 8 C6 -6 28 -6 26 8 L21 72 Q20 82 28 83 C41 84 39 102 26 102 C7 102 -2 91 0 70 Z"/>
    <path transform="translate(201 0)" d="M0 38 C-1 24 19 20 22 34 Q26 58 35 79 C45 66 51 48 52 36 C54 21 75 23 74 38 C73 56 57 85 46 96 C39 104 26 104 20 95 Q4 68 0 38 Z"/>
    <path transform="translate(282 0)" d="M4 36 C5 23 27 23 26 37 L22 92 C21 105 -1 105 0 91 Z"/>
    </g></svg>"""
    return QSvgRenderer(svg.encode())


def draw_wordmark(p, renderer, cap_height, light=False):
    """Draw the lettering with its optical center at y=0."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(cap_height / 100, cap_height / 100)
    p.translate(0, -49)
    renderer.render(p, QRectF(-10, -20, 340, 140))
    p.translate(298, 0)
    p.scale(.67, .67)
    p.translate(-53, -49)
    p.fillPath(pupil_path(1), QColor("#5e69ed" if light else "#959fff"))
    p.restore()


def draw_loading_eye(p, angle, scale=1.0, *, compact=False):
    """The two ends of the spinner take turns catching up to each other."""
    p.save()
    p.scale(scale, scale)
    pulse = .5 - .5 * math.cos(math.radians(angle))
    sweep = 140 + 134 * pulse
    start = angle - 118 - sweep / 2
    if compact:
        # Keep the center open and the stroke legible at taskbar sizes.
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(_INK, 12, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(QRectF(-18, -18, 36, 36), -round(start * 16), -round(sweep * 16))
    else:
        # A rounded leading edge trails into a thin ribbon like the seek bar.
        outside, inside = [], []
        for i in range(49):
            u = i / 48
            theta = math.radians(start + u * sweep)
            normal = QPointF(math.cos(theta), math.sin(theta))
            half = 2.0 + 3.4 * u * (2 - u)
            outside.append(normal * (19 + half))
            inside.append(normal * (19 - half))
        arc = QPainterPath(outside[0])
        arc.setFillRule(Qt.WindingFill)
        for point in outside[1:] + inside[::-1]:
            arc.lineTo(point)
        arc.closeSubpath()
        for index, half in ((0, 2.0), (-1, 5.4)):
            arc.addEllipse((outside[index] + inside[index]) / 2, half, half)
        p.fillPath(arc, _INK)
        # Echo the logo's dot-to-sparkle motion inside the open ring.
        p.scale(.41, .41)
        p.translate(-50 - 3 * pulse, -50 + pulse)
        p.fillPath(pupil_path(pulse), _INK)
    p.restore()


def draw_pulse(p, size, *, star=1.0, gaze=None, tilt=0.0, blink=0.0, status="idle", angle=0, compact=False):
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 100, size / 100)
    p.setPen(QPen(QColor("#8191ff"), 9, Qt.SolidLine, Qt.RoundCap))
    # Center the opening near two o'clock, independently of the pupil.
    p.drawArc(QRectF(5, 5, 90, 90), 65 * 16, 291 * 16)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#03a5f5"))
    p.drawEllipse(QPointF(50, 50), 34, 34)
    p.translate(50, 50)
    p.setBrush(_INK)
    if status in BUSY:
        if gaze is not None:
            p.translate(gaze)
        draw_loading_eye(p, angle, compact=compact)
    elif status == "playing":
        for x, h in ((-14, 19), (0, 40), (14, 25)):
            p.drawRoundedRect(QRectF(x - 5, -h / 2, 10, h), 5, 5)
    elif status == "paused":
        for x in (-10, 10):
            p.drawRoundedRect(QRectF(x - 6, -17, 12, 34), 5, 5)
    elif status == "error":
        p.drawRoundedRect(QRectF(-6, -22, 12, 26), 6, 6)
        p.drawEllipse(QPointF(0, 15), 6, 6)
    else:
        if gaze is not None:
            p.translate(gaze * (1 - 0.64 * star))
        p.rotate(tilt)
        p.scale(1 + 0.08 * blink, 1 - 0.86 * blink)
        p.translate(-50, -50)
        p.fillPath(pupil_path(star), _INK)
    p.restore()


def pulse_pixmap(size, status="idle", angle=0):
    # Supersample the rounded tips and narrow air gap at tray sizes.
    extent = size * 4 if size <= 64 else size
    pixmap = QPixmap(extent, extent)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    draw_pulse(painter, extent, status=status, angle=angle, compact=size <= 24)
    painter.end()
    return pixmap.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)


def pulse_icon(status="idle", angle=0):
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64):
        icon.addPixmap(pulse_pixmap(size, status, angle))
    return icon
