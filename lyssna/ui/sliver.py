"""The docked progress capsule and the idle squiggle, the twin of Sliver in legacy/ui/widgets.py.

Docked during a reading, the sliver is a slim capsule flush with the screen edge whose fill shows
progress from the bottom up: a plain bar in the theme's accent colour that rises smoothly as
each sentence lands. Paused, the fill dims. On the bottom edge the whole capsule lies flat,
turned a quarter clockwise, so the fill grows from the left.

At rest (set_rest(True), the idle pill when nothing plays) there is no capsule, only the wave from
the Lyssna logo: a dark grey line over a slightly wider soft white halo, the same in light and dark
mode. It is still but for wave(): one ripple running along it, when the owner asks.

Everything is painted here and one QTimer drives what moves. The timer runs only while the view
is on screen and something moves (the fill easing to a new level, a ripple), so a still, paused
or hidden sliver costs nothing. With theme.reduce_motion() the fill jumps to each new level.

Sizes and the squiggle's points come from layout/wave.py in the Mac's y-up coordinates; they are
flipped here into Qt's y-down widget coordinates."""

from __future__ import annotations

import math
import time
from collections.abc import Callable

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import QWidget

from . import theme
from .layout.wave import (
    CAPSULE_H,
    CAPSULE_W,
    SLIVER_H,
    SLIVER_W,
    SQUIGGLE_HALO,
    SQUIGGLE_STROKE,
    WAVE_CYCLES,
    WAVE_SECS,
    capsule_centre,
    squiggle_points,
    squiggle_size,
)

WATERLINE_SECS = 0.35  # the fill eases up (or back on a seek) over this long
DIM = 0.45             # the fill's opacity while paused

FPS = 30.0       # the fill's tween
WAVE_FPS = 60.0  # the ripple, which moves faster


def bezier(x1: float, y1: float, x2: float, y2: float) -> QEasingCurve:
    """A cubic-bezier timing curve, as Core Animation names its timing functions."""
    curve = QEasingCurve(QEasingCurve.Type.BezierSpline)
    curve.addCubicBezierSegment(QPointF(x1, y1), QPointF(x2, y2), QPointF(1.0, 1.0))
    return curve


EASE_OUT = bezier(0.0, 0.0, 0.58, 1.0)      # kCAMediaTimingFunctionEaseOut
EASE_IN = bezier(0.42, 0.0, 1.0, 1.0)       # kCAMediaTimingFunctionEaseIn
EASE_IN_OUT = bezier(0.42, 0.0, 0.58, 1.0)  # kCAMediaTimingFunctionEaseInEaseOut
EASE_DEFAULT = bezier(0.25, 0.1, 0.25, 1.0)  # kCAMediaTimingFunctionDefault: implicit layer animations, window fades


def drift(t: float, secs: float) -> float:
    """Where an autoreversing ease-in-out loop of `secs` one way is at `t` seconds: 0 to 1 and back."""
    u = (t % (2 * secs)) / secs
    return EASE_IN_OUT.valueForProgress(u if u <= 1.0 else 2.0 - u)


def blend(a: QColor, b: QColor, f: float) -> QColor:
    """`a` blended toward `b` by `f` (NSColor.blendedColorWithFraction:ofColor:)."""
    return QColor.fromRgbF(a.redF() + (b.redF() - a.redF()) * f, a.greenF() + (b.greenF() - a.greenF()) * f,
                           a.blueF() + (b.blueF() - a.blueF()) * f, a.alphaF() + (b.alphaF() - a.alphaF()) * f)


def ripple_phase(age: float) -> float:
    """The squiggle's phase `age` seconds into a ripple: eased in and out, 0 at both ends (the
    continuous form of layout.wave.wave_phases)."""
    u = min(1.0, max(0.0, age / WAVE_SECS))
    return (WAVE_CYCLES * (1 - math.cos(math.pi * u)) / 2) % 1.0


def _rounded(rect: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    r = max(0.0, min(radius, rect.width() / 2, rect.height() / 2))
    path.addRoundedRect(rect, r, r)
    return path


class Sliver(QWidget):
    """The docked capsule (reading) or the idle squiggle (set_rest(True)). set_state() sets the
    progress, the paused look and the edge; wave() ripples the squiggle. `slide` pushes the
    squiggle out past its edge and fades it (auto-hide); the view clips it, so it never shows past
    the screen edge. on_enter() hears the cursor arrive, from
    Qt's enter event (where that does not reach a window in the background, the player's panel
    watches instead and leaves on_enter unset: FloatingPanel.watch_enter)."""

    def __init__(self, parent: QWidget | None = None, edge: str = "left"):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.fraction = 0.0
        self.dim = False
        self.edge = edge
        self.rest = False
        self.slide = 0.0  # points the squiggle is pushed out past the edge, 0..SLIVER_W
        self.on_enter: Callable[[], None] | None = None
        self._shown = 0.0         # the fraction drawn now (it eases toward `fraction`)
        self._shown_dim = 1.0     # the fill's opacity drawn now
        self._from = (0.0, 1.0)   # where the fill's tween started
        self._tween: float | None = None  # seconds into the fill's tween
        self._ripple: float | None = None  # seconds into a ripple
        self._last: float | None = None
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        w, h = (SLIVER_H, SLIVER_W) if edge == "bottom" else (SLIVER_W, SLIVER_H)
        self.resize(round(w), round(h))

    # -- state --------------------------------------------------------------------------------

    def set_rest(self, on: bool) -> None:
        self.rest = bool(on)
        self._ensure_timer()
        self.update()

    def set_state(self, fraction: float, dim: bool, edge: str) -> None:
        fraction = max(0.0, min(1.0, float(fraction)))
        if fraction != self.fraction or bool(dim) != self.dim:
            if self.isVisible() and not theme.reduce_motion():
                self._from = (self._shown, self._shown_dim)
                self._tween = 0.0
            else:
                self._tween = None
        self.fraction = fraction
        self.dim = bool(dim)
        self.edge = edge
        if self._tween is None:
            self._shown, self._shown_dim = fraction, (DIM if self.dim else 1.0)
        self._ensure_timer()
        self.update()

    def set_slide(self, points: float) -> None:
        self.slide = max(0.0, min(SLIVER_W, float(points)))
        self.update()

    def wave(self) -> None:
        """At rest: one ripple along the squiggle, ending on the resting shape."""
        if not self.rest:
            return
        self._ripple = 0.0
        self._ensure_timer()

    def stop_wave(self) -> None:
        if self._ripple is not None:
            self._ripple = None
            self.update()
        self._ensure_timer()

    def waving(self) -> bool:
        return self._ripple is not None

    def animating(self) -> bool:
        """Is the frame timer running?"""
        return self._timer.isActive()

    # -- the frame timer ----------------------------------------------------------------------

    def _needs_timer(self) -> bool:
        if not self.isVisible() or theme.reduce_motion():
            return False
        if self.rest:
            return self._ripple is not None
        return self._tween is not None

    def _ensure_timer(self) -> None:
        if self._needs_timer():
            interval = round(1000 / (WAVE_FPS if self.rest else FPS))
            if self._timer.interval() != interval:
                self._timer.setInterval(interval)
            if not self._timer.isActive():
                self._last = None
                self._timer.start()
        elif self._timer.isActive():
            self._timer.stop()

    def showEvent(self, ev) -> None:
        self._last = None
        self._ensure_timer()
        super().showEvent(ev)

    def hideEvent(self, ev) -> None:
        self._timer.stop()  # every animation stops with the view
        super().hideEvent(ev)

    def enterEvent(self, ev) -> None:
        if self.on_enter is not None:
            self.on_enter()
        super().enterEvent(ev)

    def _tick(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        dt = 0.0 if self._last is None else min(0.1, max(0.0, now - self._last))  # a stalled loop must not jump
        self._last = now
        self.advance(dt)
        self.update()
        self._ensure_timer()

    def advance(self, dt: float) -> None:
        """Move every animation on by `dt` seconds (the timer calls this; so do the previews)."""
        if self.rest:
            if self._ripple is not None:
                self._ripple += dt
                if self._ripple >= WAVE_SECS:
                    self._ripple = None
            return
        if self._tween is not None:
            self._tween += dt
            u = min(1.0, self._tween / WATERLINE_SECS)
            e = EASE_OUT.valueForProgress(u)
            target_dim = DIM if self.dim else 1.0
            self._shown = self._from[0] + (self.fraction - self._from[0]) * e
            self._shown_dim = self._from[1] + (target_dim - self._from[1]) * e
            if u >= 1.0:
                self._tween = None

    def settle(self) -> None:
        """Land the fill where it is going, for a still picture."""
        self._tween = None
        self._shown, self._shown_dim = self.fraction, (DIM if self.dim else 1.0)
        self._ensure_timer()
        self.update()

    # -- geometry -----------------------------------------------------------------------------

    def _centre(self) -> tuple[float, float]:
        """The capsule's centre in widget coordinates (capsule_centre is y-up)."""
        x, y = capsule_centre(self.edge)
        height = SLIVER_W if self.edge == "bottom" else SLIVER_H
        return x, height - y

    def _transform(self) -> QTransform:
        """From the upright capsule's own coordinates (origin at its centre) to the widget's."""
        cx, cy = self._centre()
        t = QTransform().translate(cx, cy)
        return t.rotate(90) if self.edge == "bottom" else t

    def shadow_path(self) -> QPainterPath:
        """What casts the panel's shadow: the capsule; nothing at rest (the halo is enough)."""
        if self.rest:
            return QPainterPath()
        return self._transform().map(_rounded(QRectF(-CAPSULE_W / 2, -CAPSULE_H / 2, CAPSULE_W, CAPSULE_H), CAPSULE_W / 2))

    # -- painting -----------------------------------------------------------------------------

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self.rest:
            self._paint_squiggle(p)
        else:
            self._paint_capsule(p)
        p.end()

    def _paint_capsule(self, p: QPainter) -> None:
        W, H = CAPSULE_W, CAPSULE_H
        p.save()
        p.setTransform(self._transform(), True)
        body = QRectF(-W / 2, -H / 2, W, H)
        p.fillPath(_rounded(body, W / 2), theme.surface(0.97))

        # The fill: the accent from a lighter to a deeper tone, painted into its own little image
        # and cut to the waterline, then laid on at the paused or playing opacity.
        dpr = max(1.0, p.device().devicePixelRatioF())
        img = QImage(max(1, math.ceil(W * dpr)), max(1, math.ceil(H * dpr)), QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)
        q = QPainter(img)
        q.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        q.translate(W / 2, H / 2)

        # As a CAGradientLayer does: worked out in the unit square (y up) and stretched over the
        # body, so the gradient runs from corner to corner of the tall, thin capsule.
        accent = theme.accent()
        grad = QLinearGradient(QPointF(0.0, 0.0), QPointF(1.0, 1.0))
        grad.setColorAt(0.0, blend(accent, QColor(255, 255, 255), 0.28))
        grad.setColorAt(0.32, accent)
        grad.setColorAt(1.0, blend(accent, QColor(0, 0, 0), 0.22))
        q.save()
        q.translate(-W / 2, H / 2)
        q.scale(W, -H)
        q.fillRect(QRectF(0.0, 0.0, 1.0, 1.0), grad)
        q.restore()

        fill_h = max(W, H * self._shown)
        top = H / 2 - fill_h
        outside = QPainterPath()
        outside.addRect(body.adjusted(-1, -1, 1, 1))
        outside = outside.subtracted(_rounded(QRectF(-W / 2, top, W, fill_h), W / 2))
        q.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
        q.fillPath(outside, QColor(0, 0, 0))
        q.end()
        p.setOpacity(self._shown_dim)
        p.drawImage(body, img)
        p.setOpacity(1.0)

        p.setPen(QPen(theme.hairline(), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(_rounded(body.adjusted(0.5, 0.5, -0.5, -0.5), W / 2 - 0.5))
        p.restore()

    def squiggle_path(self) -> QPainterPath:
        """The squiggle as drawn now, upright, in the capsule's own coordinates (origin at its
        centre, y down)."""
        sw, sh = squiggle_size()
        phase = 0.0 if self._ripple is None else ripple_phase(self._ripple)
        path = QPainterPath()
        for i, (x, y) in enumerate(squiggle_points(phase)):
            pt = QPointF(x - sw / 2, sh / 2 - y)  # the Mac's y-up layer into y-down
            if i == 0:
                path.moveTo(pt)
            else:
                path.lineTo(pt)
        return path

    def _paint_squiggle(self, p: QPainter) -> None:
        d = self.slide
        opacity = max(0.0, 1.0 - d / SLIVER_W)
        if opacity <= 0.0:
            return
        if opacity >= 1.0:
            self._draw_squiggle(p, d)
            return
        # The Mac fades the squiggle's layer, halo and line as one picture; faded one by one the
        # halo would show through the line. So: drawn whole into an image, and the image faded.
        dpr = max(1.0, p.device().devicePixelRatioF())
        img = QImage(max(1, math.ceil(self.width() * dpr)), max(1, math.ceil(self.height() * dpr)),
                     QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)
        q = QPainter(img)
        q.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._draw_squiggle(q, d)
        q.end()
        p.save()
        p.setOpacity(opacity)
        p.drawImage(QRectF(0, 0, self.width(), self.height()), img)
        p.restore()

    def _draw_squiggle(self, p: QPainter, d: float) -> None:
        """The halo and the line, pushed `d` out past the edge, at full strength."""
        out = {"left": (-d, 0.0), "right": (d, 0.0), "bottom": (0.0, d)}[self.edge]
        p.save()
        p.translate(*out)
        p.setTransform(self._transform(), True)
        path = self.squiggle_path()
        for color, width in ((theme.squiggle_outline(), SQUIGGLE_STROKE + SQUIGGLE_HALO), (theme.squiggle_fill(), SQUIGGLE_STROKE)):
            pen = QPen(color, width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        p.restore()
