"""Sanger chromatogram preview for ABI ``.ab1`` files.

``ChromatogramView`` draws the four fluorescence traces with the base calls,
their positions and a Phred quality bar for every base. Low-quality bases are
marked and the ends outside the good region (Mott trimming) are shaded.
``SangerTracePanel`` is the Preview page: toolbar, summary, the chromatogram
and saving the read as FASTA or FASTQ.
"""

from __future__ import annotations

# Imports are module level on purpose: on Python 3.15 a function-local
# ``from concurrent.futures import ThreadPoolExecutor`` can stay a non-callable
# ``lazy_import`` proxy (see msa_coordinates.py).
import bisect
import concurrent.futures.thread as _cf_thread
import html
import math
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QPolygonF, QShortcut, QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollBar,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from repeatviewer.backends import sanger_align as sa
from repeatviewer.backends import sanger_trace as st
from repeatviewer.widgets.preview_controls import (
    ANNOTATION_ZOOM_SLIDER_WIDTH,
    OVERVIEW_SELECT_FIT_HEIGHT,
    ZOOM_SLIDER_HEIGHT,
    _OVERVIEW_POSITION_SPIN_WIDTH as OVERVIEW_POSITION_SPIN_WIDTH,
    apply_annotation_zoom_slider_style,
    make_overview_zoom_button,
    make_toolbar_icon_button,
    style_compact_button,
    style_compact_spin,
)
from repeatviewer.widgets.spin_boxes import NoWheelSlider, NoWheelSpinBox
from repeatviewer.widgets.help_button import make_help_button

SANGER_HELP = (
    "<b>Sanger result</b>: an ABI .ab1 or SCF .scf chromatogram, or a Phred .phd.1 "
    "file (base calls and quality only, no traces).<br>"
    "The four curves are the fluorescence of each dye: "
    "<span style='color:#1a9c3a'><b>A</b></span>, "
    "<span style='color:#2563eb'><b>C</b></span>, <b>G</b> and "
    "<span style='color:#dc2626'><b>T</b></span>. Above them are the called bases "
    "and a bar for each base's quality (Phred: 20 = 1 error in 100, 30 = 1 in 1,000).<br>"
    "Bases below Q20 are marked red. The grey ends are outside the good region "
    "(Mott trimming); <b>N</b> is a base the basecaller could not call.<br>"
    "The slider, pinch on the trackpad, <b>Shift + scroll</b> or ⌘ + / ⌘ − zoom; "
    "scrolling moves along the read; <b>− / +</b> make the peaks shorter or taller. Type a range in the position boxes and press <b>Select</b> to zoom "
    "to it; <b>Fit</b> shows the whole read. "
    "<b>Click</b> a base to select it, <b>drag</b> to select several, then copy or find them.<br>"
    "<b>Reverse complement</b> shows a read from a reverse primer in the forward direction.<br>"
    "<b>Save</b> writes the read (or its good region) as FASTA or FASTQ next to the .ab1 file."
)

TRACE_COLORS = {
    "A": QColor("#1a9c3a"),
    "C": QColor("#2563eb"),
    "G": QColor("#222222"),
    "T": QColor("#dc2626"),
}
_LOW_Q_COLOR = QColor("#dc2626")
# Pixels per trace sample at the right end of the zoom slider, and when a
# read opens (about 25 px per base: letters readable, peaks well apart).
_MAX_X_SCALE = 8.0
_OPEN_X_SCALE = 2.0
# Per −/+ click: peak height. Per ⌘+ / ⌘−: zoom.
_HEIGHT_STEP = 1.2
_ZOOM_STEP = 1.25
# Fine slider steps so dragging it zooms smoothly (same look as the Overview).
_SLIDER_MAX = 1000


def _is_dark(widget: QWidget) -> bool:
    return widget.palette().window().color().lightness() < 128


def base_color(base: str, dark: bool = False) -> QColor:
    if base == "G" and dark:
        return QColor("#e5e5e5")
    return TRACE_COLORS.get(base, QColor("#9ca3af"))


class ChromatogramView(QWidget):
    """Paints one read and scrolls/zooms it itself.

    The widget is as wide as the window; ``offset`` is how far the read is
    scrolled (in content pixels). Zooming changes the scale and the offset
    together, so the point under the cursor stays put and the view is redrawn
    once at full sharpness (no stretched bitmap, no resize-then-scroll jump).
    """

    selectionChanged = Signal(int, int)  # start, end (0-based, end exclusive); -1 = none
    viewChanged = Signal()  # scale, offset or size changed

    _RULER_H = 16
    _REF_H = 18
    _BASE_H = 18
    _QUAL_H = 34
    _GAP = 6
    _MARGIN_X = 14

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._trace: st.SangerTrace | None = None
        self._x_scale = _OPEN_X_SCALE
        self._offset = 0.0
        self._y_gain = 1.0
        self._shade_ends = True
        self._clear = (0, 0)
        self._full_height = 1
        self._sel: tuple[int, int] | None = None
        self._drag_anchor: int | None = None
        self._drag_x: float | None = None
        self._hover = -1
        # Alignment to a reference: read index → reference position (-1 =
        # inserted in the read) and the reference bases deleted before a base.
        self._aln = None
        self._aln_map: dict[int, int] = {}
        self._aln_dels: dict[int, str] = {}
        # While dragging past an edge, keep scrolling (and extending the selection).
        self._edge_timer = QTimer(self)
        self._edge_timer.setInterval(16)
        self._edge_timer.timeout.connect(self._edge_scroll)
        self.setMouseTracking(True)
        self.setMinimumHeight(220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, False)
        self._letter_font = QFont(self.font())
        self._letter_font.setFamily("Menlo")
        self._letter_font.setStyleHint(QFont.StyleHint.Monospace)
        self._letter_font.setBold(True)
        self._small_font = QFont(self.font())
        self._small_font.setPointSizeF(max(7.0, self.font().pointSizeF() - 2))

    # -- state ---------------------------------------------------------------
    def set_trace(self, trace: st.SangerTrace | None) -> None:
        self._trace = trace
        self._clear = trace.clear_range() if trace is not None else (0, 0)
        # One peak height for the whole read (from its good region), so peaks
        # keep their size while zooming and scrolling; − / + change it.
        if trace is not None:
            cs, ce = self._clear
            self._full_height = (trace.display_max(cs, ce) if ce - cs >= 20
                                 else trace.display_max())
        self._sel = None
        self._hover = -1
        self._aln = None
        self._aln_map, self._aln_dels = {}, {}
        self._set_view(self._x_scale, self._offset)

    def set_alignment(self, aln) -> None:
        """Show a ``ReadAlignment`` (or None) as a reference row above the calls."""
        self._aln = aln
        self._aln_map = aln.read_map() if aln is not None else {}
        self._aln_dels = aln.deletions() if aln is not None else {}
        self._hover = -1
        self.update()

    def alignment(self):
        return self._aln

    def trace(self) -> st.SangerTrace | None:
        return self._trace

    def x_scale(self) -> float:
        return self._x_scale

    def offset(self) -> float:
        return self._offset

    def content_width(self) -> float:
        n = self._trace.trace_length if self._trace is not None else 0
        return n * self._x_scale + 2 * self._MARGIN_X

    def fit_scale(self) -> float:
        n = self._trace.trace_length if self._trace is not None else 0
        width = self.width() - 2 * self._MARGIN_X
        if n <= 0 or width <= 0:
            return _OPEN_X_SCALE
        return min(_MAX_X_SCALE, width / n)

    def _set_view(self, scale: float, offset: float) -> None:
        scale = max(self.fit_scale(), min(_MAX_X_SCALE, float(scale)))
        self._x_scale = scale
        max_off = max(0.0, self.content_width() - self.width())
        self._offset = max(0.0, min(max_off, float(offset)))
        self.update()
        self.viewChanged.emit()

    def set_x_scale(self, scale: float, anchor_x: float | None = None) -> None:
        """Zoom to ``scale`` px per trace sample, keeping ``anchor_x`` (widget x) still."""
        if anchor_x is None:
            anchor_x = self.width() / 2
        sample = (self._offset + anchor_x - self._MARGIN_X) / self._x_scale
        scale = max(self.fit_scale(), min(_MAX_X_SCALE, float(scale)))
        self._set_view(scale, self._MARGIN_X + sample * scale - anchor_x)

    def zoom_by(self, factor: float, anchor_x: float | None = None) -> None:
        self.set_x_scale(self._x_scale * factor, anchor_x)

    def set_offset(self, offset: float) -> None:
        self._set_view(self._x_scale, offset)

    def scroll_by(self, dx: float) -> None:
        self._set_view(self._x_scale, self._offset + dx)

    def y_gain(self) -> float:
        return self._y_gain

    def set_y_gain(self, gain: float) -> None:
        self._y_gain = max(0.1, min(20.0, float(gain)))
        self.update()

    def set_shade_ends(self, on: bool) -> None:
        self._shade_ends = bool(on)
        self.update()

    def selection(self) -> tuple[int, int] | None:
        return self._sel

    def set_selection(self, start: int, end: int) -> None:
        if self._trace is None or end <= start:
            new = None
        else:
            new = (max(0, start), min(self._trace.length, end))
        if new == self._sel:
            return
        self._sel = new
        self.update()
        self.selectionChanged.emit(*(new if new is not None else (-1, -1)))

    def visible_bases(self) -> tuple[int, int]:
        """First and last base in view (0-based)."""
        return (max(0, self.base_at_widget(0)),
                max(0, self.base_at_widget(self.width())))

    # -- geometry (content coordinates; widget x = content x - offset) --------
    def sample_x(self, sample: float) -> float:
        return self._MARGIN_X + sample * self._x_scale

    def base_x(self, index: int) -> float:
        assert self._trace is not None
        return self.sample_x(self._trace.peaks[index])

    def base_at(self, x: float) -> int:
        """Index of the base whose peak is nearest to content ``x`` (-1 when none)."""
        if self._trace is None or not self._trace.peaks:
            return -1
        sample = (x - self._MARGIN_X) / self._x_scale
        peaks = self._trace.peaks
        lo = bisect.bisect_left(peaks, sample)
        return min((i for i in (lo - 1, lo) if 0 <= i < len(peaks)),
                   key=lambda i: abs(peaks[i] - sample))

    def base_at_widget(self, x: float) -> int:
        return self.base_at(x + self._offset)

    def _base_span(self, index: int) -> tuple[float, float]:
        """Left and right edge of a base's column (halfway to its neighbours)."""
        peaks = self._trace.peaks  # type: ignore[union-attr]
        x = self.base_x(index)
        left = (x + self.base_x(index - 1)) / 2 if index > 0 else x - 6 * self._x_scale
        right = (x + self.base_x(index + 1)) / 2 if index + 1 < len(peaks) else x + 6 * self._x_scale
        return left, right

    def ensure_base_visible(self, index: int) -> None:
        if self._trace is None or not (0 <= index < self._trace.length):
            return
        x = self.base_x(index) - self._offset
        if x < self.width() * 0.1 or x > self.width() * 0.9:
            self.set_offset(self.base_x(index) - self.width() / 3)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self._set_view(self._x_scale, self._offset)

    # -- painting ------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802 (Qt API)
        p = QPainter(self)
        pal = self.palette()
        p.fillRect(self.rect(), pal.base())
        trace = self._trace
        if trace is None or not trace.peaks:
            p.setPen(pal.text().color())
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No trace data")
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.translate(-self._offset, 0)
        dark = _is_dark(self)
        text = pal.text().color()
        muted = QColor(text)
        muted.setAlpha(140)
        x0 = event.rect().left() + self._offset - 20
        x1 = event.rect().right() + self._offset + 20
        h = self.height()

        ruler_y = 2
        ref_y = ruler_y + self._RULER_H
        base_y = ref_y + (self._REF_H if self._aln is not None else 0)
        qual_y = base_y + self._BASE_H + 2
        trace_top = qual_y + self._QUAL_H + self._GAP
        trace_bottom = h - 6
        trace_h = max(20, trace_bottom - trace_top)

        first = max(0, self.base_at(x0) - 1)
        last = min(trace.length - 1, self.base_at(x1) + 1)

        if self._sel is not None:
            s, e = self._sel
            left = self._base_span(s)[0]
            right = self._base_span(e - 1)[1]
            sel = QColor(pal.highlight().color())
            sel.setAlpha(60)
            p.fillRect(QRectF(left, 0, right - left, h), sel)

        # Quality bars, base letters and the ruler.
        letter_font = self._letter_font
        letter_font.setPointSizeF(max(7.0, min(12.0, 4.0 + self._x_scale * 2.2)))
        fm = QFontMetrics(letter_font)
        spacing = self._x_scale * (trace.trace_length / max(1, trace.length))
        show_letters = spacing >= fm.horizontalAdvance("W") * 0.9
        step = 10 if spacing >= 5 else (50 if spacing >= 1 else 100)
        good_bar = QColor("#60a5fa") if not dark else QColor("#3b82f6")
        good_bar.setAlpha(170)
        low_bar = QColor(_LOW_Q_COLOR)
        low_bar.setAlpha(170)
        tint = QColor(_LOW_Q_COLOR)
        tint.setAlpha(40)
        p.setFont(letter_font)
        for i in range(first, last + 1):
            left, right = self._base_span(i)
            q = trace.quality[i] if i < len(trace.quality) else 0
            bar_w = max(1.0, (right - left) - 1.0)
            bar_h = min(1.0, q / 60.0) * self._QUAL_H
            low = q < st.LOW_QUALITY
            p.fillRect(QRectF(left + 0.5, qual_y + self._QUAL_H - bar_h, bar_w, bar_h),
                       low_bar if low else good_bar)
            if show_letters:
                if low:
                    p.fillRect(QRectF(left + 0.5, base_y, bar_w, self._BASE_H), tint)
                base = trace.sequence[i]
                p.setPen(base_color(base, dark))
                x = self.base_x(i)
                p.drawText(QRectF(x - 10, base_y, 20, self._BASE_H),
                           Qt.AlignmentFlag.AlignCenter, base)
        if self._aln is not None:
            self._paint_reference_row(p, first, last, ref_y, show_letters, dark, muted)
        p.setFont(self._small_font)
        p.setPen(muted)
        for i in range(first - first % step + step - 1, last + 1, step):
            x = self.base_x(i)
            p.drawLine(QPointF(x, ref_y - 3), QPointF(x, ref_y))
            p.drawText(QRectF(x - 30, ruler_y, 60, self._RULER_H - 3),
                       Qt.AlignmentFlag.AlignCenter, str(i + 1))
        q_threshold = QPen(QColor(_LOW_Q_COLOR.red(), _LOW_Q_COLOR.green(), _LOW_Q_COLOR.blue(), 110))
        q_threshold.setStyle(Qt.PenStyle.DashLine)
        p.setPen(q_threshold)
        y20 = qual_y + self._QUAL_H - (st.LOW_QUALITY / 60.0) * self._QUAL_H
        p.drawLine(QPointF(x0, y20), QPointF(x1, y20))

        # Traces: at most ~2 points per pixel, so drawing stays quick at any zoom.
        n = trace.trace_length
        s0 = max(0, int((x0 - self._MARGIN_X) / self._x_scale) - 1)
        s1 = min(n, int((x1 - self._MARGIN_X) / self._x_scale) + 2)
        yscale = trace_h / self._full_height * self._y_gain
        dpr = self.devicePixelRatioF()
        stride = max(1, int(0.5 / max(self._x_scale, 1e-6)))
        p.save()
        p.setClipRect(QRectF(x0, trace_top, x1 - x0, trace_h + 2))
        for base in "ACGT":
            data = trace.traces.get(base) or []
            hi = min(s1, len(data))
            if hi <= s0:
                continue
            if stride == 1:
                pts = [QPointF(self.sample_x(s), trace_bottom - data[s] * yscale)
                       for s in range(s0, hi)]
            else:
                # Keep each bucket's tallest point so peaks are not lost.
                pts = []
                for s in range(s0, hi, stride):
                    chunk = data[s:min(hi, s + stride)]
                    v = max(chunk)
                    pts.append(QPointF(self.sample_x(s + chunk.index(v)),
                                       trace_bottom - v * yscale))
            # A 1-device-pixel cosmetic pen is hundreds of times faster to
            # draw antialiased than a wider pen (which is what made zooming
            # and selecting stutter). On a Retina screen draw it twice, one
            # device pixel apart, so the line keeps its weight.
            pen = QPen(base_color(base, dark))
            pen.setWidthF(1.0)
            pen.setCosmetic(True)
            p.setPen(pen)
            poly = QPolygonF(pts)
            p.drawPolyline(poly)
            if dpr > 1.25:
                p.drawPolyline(poly.translated(0.0, -1.0 / dpr))
        p.restore()
        p.setPen(QPen(muted, 1))
        p.drawLine(QPointF(x0, trace_bottom + 0.5), QPointF(x1, trace_bottom + 0.5))
        if not trace.has_traces:
            p.save()
            p.resetTransform()
            p.setPen(muted)
            p.drawText(QRectF(0, trace_top, self.width(), trace_h), Qt.AlignmentFlag.AlignCenter,
                       "This file has the base calls and their quality, but no fluorescence traces.\n"
                       "Open the .ab1 or .scf file of the same read to see the chromatogram.")
            p.restore()

        if self._shade_ends:
            shade = QColor(128, 128, 128, 70 if not dark else 90)
            cs, ce = self._clear
            if ce <= cs:
                p.fillRect(QRectF(x0, 0, x1 - x0, h), shade)
            else:
                left_edge = self._base_span(cs)[0]
                right_edge = self._base_span(ce - 1)[1]
                if left_edge > x0:
                    p.fillRect(QRectF(x0, 0, left_edge - x0, h), shade)
                if right_edge < x1:
                    p.fillRect(QRectF(right_edge, 0, x1 - right_edge, h), shade)
        p.end()

    def _paint_reference_row(self, p: QPainter, first: int, last: int, y: float,
                             show_letters: bool, dark: bool, muted: QColor) -> None:
        """Reference bases over the read: differences highlighted, matches quiet."""
        trace = self._trace
        assert trace is not None and self._aln is not None
        aln = self._aln
        h = self._REF_H
        diff_bg = QColor("#f59e0b")
        diff_bg.setAlpha(120)
        n_bg = QColor("#facc15")
        n_bg.setAlpha(90)
        gap_bg = QColor(_LOW_Q_COLOR)
        gap_bg.setAlpha(110)
        match_color = QColor(muted)
        letter_font = self._letter_font
        p.setFont(letter_font)
        for i in range(first, last + 1):
            if i not in self._aln_map:
                continue
            pos = self._aln_map[i]
            left, right = self._base_span(i)
            x = self.base_x(i)
            rect = QRectF(left + 0.5, y, max(1.0, right - left - 1.0), h - 2)
            if pos < 0:
                p.fillRect(rect, gap_bg)
                letter, color = "-", QColor(_LOW_Q_COLOR)
            else:
                letter = aln.ref_base(pos)
                read_base = trace.sequence[i]
                if read_base == "N":
                    p.fillRect(rect, n_bg)
                    color = base_color(letter, dark)
                elif read_base != letter:
                    p.fillRect(rect, diff_bg)
                    color = base_color(letter, dark)
                else:
                    color = match_color
            if show_letters:
                p.setPen(color)
                p.drawText(QRectF(x - 10, y, 20, h - 2), Qt.AlignmentFlag.AlignCenter, letter)
            # Reference bases missing from the read, between this base and the last.
            missing = self._aln_dels.get(i)
            if missing:
                prev_x = self.base_x(i - 1) if i > 0 else left - (right - left)
                k = len(missing)
                room = (x - prev_x) / (k + 1)
                gap_rect = QRectF(prev_x + room * 0.5, y, room * k, h - 2)
                p.fillRect(gap_rect, gap_bg)
                p.setPen(QColor(_LOW_Q_COLOR))
                if show_letters and room >= 7 and k <= 8:
                    for j, base in enumerate(missing):
                        xj = prev_x + room * (j + 1)
                        p.drawText(QRectF(xj - 8, y, 16, h - 2), Qt.AlignmentFlag.AlignCenter, base)
                        p.drawText(QRectF(xj - 8, y + h, 16, self._BASE_H),
                                   Qt.AlignmentFlag.AlignCenter, "-")
                else:
                    p.drawText(QRectF(gap_rect.left() - 20, y, gap_rect.width() + 40, h - 2),
                               Qt.AlignmentFlag.AlignCenter, f"Δ{k}")

    # -- trackpad, wheel -------------------------------------------------------
    def event(self, event) -> bool:  # noqa: N802 (Qt API)
        if event.type() == QEvent.Type.NativeGesture:
            kind = event.gestureType()
            if kind == Qt.NativeGestureType.ZoomNativeGesture:
                # Pinch: value is the change in scale for this step.
                self.zoom_by(math.exp(float(event.value())), event.position().x())
                return True
            if kind == Qt.NativeGestureType.SmartZoomNativeGesture:
                # Two-finger double tap: fit, or back to a readable zoom.
                if self._x_scale > self.fit_scale() * 1.05:
                    self.set_x_scale(self.fit_scale())
                else:
                    self.set_x_scale(_OPEN_X_SCALE, event.position().x())
                return True
            if kind in (Qt.NativeGestureType.BeginNativeGesture,
                        Qt.NativeGestureType.EndNativeGesture):
                return True
        return super().event(event)

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt API)
        pixel = event.pixelDelta()
        angle = event.angleDelta()
        mods = event.modifiers()
        if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            # Shift+scroll (as on the sequence Overview) and Ctrl/⌘+wheel zoom.
            # Proportional to the scroll, so a trackpad zooms smoothly.
            d = angle.y() or angle.x()
            if d:
                self.zoom_by(math.pow(1.0015, d), event.position().x())
            event.accept()
            return
        # Trackpads send exact pixels; mouse wheels send notches.
        if not pixel.isNull():
            dx = -(pixel.x() if abs(pixel.x()) >= abs(pixel.y()) else pixel.y())
        else:
            d = angle.x() if abs(angle.x()) >= abs(angle.y()) else angle.y()
            dx = -d / 120.0 * 60.0
        if dx:
            self.scroll_by(dx)
        event.accept()

    # -- mouse ---------------------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if self._trace is None or event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        QToolTip.hideText()
        i = self.base_at_widget(event.position().x())
        if i < 0:
            return
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier and self._sel is not None:
            s, e = self._sel
            self._drag_anchor = s if i >= s else e - 1
        else:
            self._drag_anchor = i
        self._drag_x = event.position().x()
        self._extend_drag()

    def _extend_drag(self) -> None:
        if self._drag_anchor is None or self._drag_x is None:
            return
        i = self.base_at_widget(self._drag_x)
        a = self._drag_anchor
        self.set_selection(min(a, i), max(a, i) + 1)

    def _edge_scroll(self) -> None:
        if self._drag_x is None:
            self._edge_timer.stop()
            return
        edge = 30
        if self._drag_x < edge:
            self.scroll_by(-(edge - self._drag_x) * 0.6)
        elif self._drag_x > self.width() - edge:
            self.scroll_by((self._drag_x - (self.width() - edge)) * 0.6)
        else:
            self._edge_timer.stop()
        self._extend_drag()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if self._trace is None:
            return
        x = event.position().x()
        if self._drag_anchor is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._drag_x = x
            self._extend_drag()
            if (x < 30 or x > self.width() - 30) and not self._edge_timer.isActive():
                self._edge_timer.start()
            return  # no tooltip while selecting
        i = self.base_at_widget(x)
        if i == self._hover:
            return
        self._hover = i
        if 0 <= i < self._trace.length:
            q = self._trace.quality[i]
            note = "  (low quality)" if q < st.LOW_QUALITY else ""
            if self._aln is not None and i in self._aln_map:
                pos = self._aln_map[i]
                if pos < 0:
                    note += "\nNot in the reference (insertion in the read)"
                else:
                    ref_base = self._aln.ref_base(pos)
                    same = "" if ref_base == self._trace.sequence[i] else "  ≠ read"
                    note += f"\n{self._aln.ref_name} {pos + 1:,}: {ref_base}{same}"
                if i in self._aln_dels:
                    gap = self._aln_dels[i]
                    note += f"\nMissing from the read just before: {gap} ({len(gap)} bp)"
            if self._trace.sequence[i] == "N":
                peak = self._trace.strongest_at(i)
                if peak:
                    note += f"\nTallest peak here: {peak}"
            QToolTip.showText(
                event.globalPosition().toPoint(),
                f"Base {i + 1}: {self._trace.sequence[i]}   Q{q}{note}",
                self,
            )

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self._drag_anchor = None
        self._drag_x = None
        self._edge_timer.stop()
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self._hover = -1
        super().leaveEvent(event)


class SangerTracePanel(QWidget):
    """Preview page for an ``.ab1`` file."""

    openRequested = Signal(object)
    fileWritten = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._path: Path | None = None
        self._forward: st.SangerTrace | None = None
        self._find_from = 0
        self._syncing = False
        self.setObjectName("sangerDocument")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "QWidget#sangerDocument, QWidget#sangerBar { background: palette(window); }"
            " QWidget#sangerHolder { background: palette(base);"
            " border: 1px solid palette(mid); border-radius: 8px; }"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        bar = QWidget(self)
        bar.setObjectName("sangerBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(8, 5, 8, 0)
        bl.setSpacing(6)
        # Same zoom controls as the sequence Overview toolbar: −/+, slider,
        # position range, Select and Fit.
        # − / + change the peak height; the slider (and pinch) zoom.
        self.zoom_out = make_overview_zoom_button("−", bar)
        self.zoom_out.setToolTip("Shorter peaks (hold to repeat)")
        self.zoom_in = make_overview_zoom_button("+", bar)
        self.zoom_in.setToolTip("Taller peaks (hold to repeat)")
        for btn in (self.zoom_out, self.zoom_in):
            btn.setAutoRepeat(True)
            btn.setAutoRepeatDelay(300)
            btn.setAutoRepeatInterval(60)
        self.zoom_slider = NoWheelSlider(Qt.Orientation.Horizontal, bar)
        self.zoom_slider.setObjectName("annotationZoomSlider")
        self.zoom_slider.setRange(0, _SLIDER_MAX)
        self.zoom_slider.setSingleStep(10)
        self.zoom_slider.setPageStep(60)
        self.zoom_slider.setFixedWidth(ANNOTATION_ZOOM_SLIDER_WIDTH)
        self.zoom_slider.setFixedHeight(ZOOM_SLIDER_HEIGHT)
        self.zoom_slider.setToolTip(
            "Zoom: left = whole read, right = maximum zoom. "
            "Pinch on the trackpad or Shift+scroll also zoom."
        )
        apply_annotation_zoom_slider_style(self.zoom_slider)
        self.pos_start = self._position_spin(bar, "Position from: first base to show. Select zooms to this range.")
        self.to_label = QLabel("to", bar)
        self.pos_end = self._position_spin(bar, "Position to: last base to show. Select zooms to this range.")
        self.select_button = QPushButton("Select", bar)
        self.select_button.setToolTip("Zoom to the Position range and center it in the window")
        self.fit_button = QPushButton("Fit", bar)
        self.fit_button.setToolTip("Fit the whole read to the visible width · Drag on the trace to select bases")
        for btn, glyph in ((self.select_button, "select"), (self.fit_button, "fit")):
            btn.setFixedHeight(OVERVIEW_SELECT_FIT_HEIGHT)
            style_compact_button(btn)
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            make_toolbar_icon_button(btn, glyph, btn.text())
        for w in (self.zoom_out, self.zoom_in, self.zoom_slider, self.pos_start,
                  self.to_label, self.pos_end, self.select_button, self.fit_button):
            bl.addWidget(w, 0, Qt.AlignmentFlag.AlignVCenter)
        bl.addSpacing(12)
        self.revcomp_box = QCheckBox("Reverse complement", bar)
        self.revcomp_box.setToolTip("Show the read from the other strand, e.g. for a reverse primer")
        bl.addWidget(self.revcomp_box)
        self.shade_box = QCheckBox("Shade low-quality ends", bar)
        self.shade_box.setChecked(True)
        bl.addWidget(self.shade_box)
        bl.addSpacing(6)
        self.find_edit = QLineEdit(bar)
        self.find_edit.setPlaceholderText("Find bases…")
        self.find_edit.setClearButtonEnabled(True)
        self.find_edit.setFixedWidth(150)
        self.find_edit.setToolTip("Type bases and press Enter; Enter again finds the next match")
        bl.addWidget(self.find_edit)
        bl.addStretch(1)
        self.align_button = QPushButton("Align", bar)
        self.align_button.setToolTip(
            "Align this read to a reference (plasmid, gene or genome) and mark every "
            "difference; or align several reads of one clone together"
        )
        self._align_menu = QMenu(self.align_button)
        self._align_menu.aboutToShow.connect(self._fill_align_menu)
        self.align_button.setMenu(self._align_menu)
        bl.addWidget(self.align_button)
        self.copy_button = QPushButton("Copy", bar)
        copy_menu = QMenu(self.copy_button)
        copy_menu.addAction("Selected Bases", self.copy_selection)
        copy_menu.addAction("Whole Read", lambda: self._copy(trimmed=False))
        copy_menu.addAction("Good Region", lambda: self._copy(trimmed=True))
        self.copy_button.setMenu(copy_menu)
        bl.addWidget(self.copy_button)
        self.save_button = QPushButton("Save", bar)
        save_menu = QMenu(self.save_button)
        save_menu.addAction("Read as FASTA…", lambda: self.save_read("fasta", trimmed=False))
        save_menu.addAction("Read as FASTQ…", lambda: self.save_read("fastq", trimmed=False))
        save_menu.addSeparator()
        save_menu.addAction("Good Region as FASTA…", lambda: self.save_read("fasta", trimmed=True))
        save_menu.addAction("Good Region as FASTQ…", lambda: self.save_read("fastq", trimmed=True))
        self.save_button.setMenu(save_menu)
        bl.addWidget(self.save_button)
        bl.addWidget(make_help_button(bar, "Sanger chromatogram", SANGER_HELP))
        root.addWidget(bar)

        self.summary = QLabel(self)
        self.summary.setTextFormat(Qt.TextFormat.RichText)
        self.summary.setWordWrap(True)
        self.summary.setContentsMargins(10, 0, 10, 0)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.summary)

        # Shown once the read is aligned: where, how well, and ◀ ▶ through
        # the differences.
        self.align_bar = QWidget(self)
        abl = QHBoxLayout(self.align_bar)
        abl.setContentsMargins(10, 0, 10, 0)
        abl.setSpacing(6)
        self.align_label = QLabel(self.align_bar)
        self.align_label.setTextFormat(Qt.TextFormat.RichText)
        self.prev_diff = QPushButton("◀ Previous", self.align_bar)
        self.next_diff = QPushButton("Next ▶", self.align_bar)
        self.clear_align = QPushButton("Clear", self.align_bar)
        for b, tip in ((self.prev_diff, "Previous difference from the reference"),
                       (self.next_diff, "Next difference from the reference"),
                       (self.clear_align, "Hide the reference")):
            b.setToolTip(tip)
            b.setFixedHeight(OVERVIEW_SELECT_FIT_HEIGHT)
            style_compact_button(b)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        abl.addWidget(self.align_label, 1)
        abl.addWidget(self.prev_diff)
        abl.addWidget(self.next_diff)
        abl.addWidget(self.clear_align)
        self.align_bar.hide()
        root.addWidget(self.align_bar)

        holder = QWidget(self)
        holder.setObjectName("sangerHolder")
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(1, 1, 1, 1)
        self.view = ChromatogramView(holder)
        self.hbar = QScrollBar(Qt.Orientation.Horizontal, holder)
        hl.addWidget(self.view, 1)
        hl.addWidget(self.hbar)
        outer = QHBoxLayout()
        outer.setContentsMargins(8, 0, 8, 0)
        outer.addWidget(holder)
        root.addLayout(outer, 1)

        self.status = QLabel(self)
        self.status.setContentsMargins(10, 0, 10, 6)
        root.addWidget(self.status)

        self.zoom_in.clicked.connect(lambda: self.view.set_y_gain(self.view.y_gain() * _HEIGHT_STEP))
        self.zoom_out.clicked.connect(lambda: self.view.set_y_gain(self.view.y_gain() / _HEIGHT_STEP))
        self.zoom_slider.valueChanged.connect(self._on_zoom_slider)
        self.view.viewChanged.connect(self._sync_zoom_controls)
        self.hbar.valueChanged.connect(self._on_hbar)
        self.select_button.clicked.connect(self.zoom_to_positions)
        # ⌘+ / ⌘− (Ctrl elsewhere) while the chromatogram has focus.
        for keys, factor in ((QKeySequence.StandardKey.ZoomIn, _ZOOM_STEP),
                             (QKeySequence.StandardKey.ZoomOut, 1 / _ZOOM_STEP)):
            sc = QShortcut(QKeySequence(keys), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(lambda f=factor: self.view.zoom_by(f))
        self.view.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.fit_button.clicked.connect(self.fit_read)
        self.revcomp_box.toggled.connect(self._apply_orientation)
        self.shade_box.toggled.connect(self.view.set_shade_ends)
        self.find_edit.returnPressed.connect(self.find_next)
        self.find_edit.textChanged.connect(self._reset_find)
        self.view.selectionChanged.connect(self._on_selection)
        self.prev_diff.clicked.connect(lambda: self.goto_difference(-1))
        self.next_diff.clicked.connect(lambda: self.goto_difference(1))
        self.clear_align.clicked.connect(self.clear_alignment)
        self._alignment = None
        self._align_job = None
        self._align_timer = QTimer(self)
        self._align_timer.setInterval(100)
        self._align_timer.timeout.connect(self._poll_align_job)

    # -- loading -------------------------------------------------------------
    def load(self, path: Path) -> None:
        self._path = Path(path)
        try:
            trace = st.load_trace(self._path)
        except ValueError as exc:
            self._forward = None
            self.view.set_trace(None)
            self.summary.setText(f"<b>{self._path.name}</b>: {exc}")
            self.status.setText("")
            return
        same_file = self._forward is not None and self._forward.path == trace.path
        self._forward = trace
        if not same_file:
            self._set_alignment(None)
        if not same_file:
            # A new read starts forward and at its first base; reloading the
            # same file (tab switch, file changed) keeps how it was shown.
            self.revcomp_box.blockSignals(True)
            self.revcomp_box.setChecked(False)
            self.revcomp_box.blockSignals(False)
        keep = (self.view.x_scale(), self.view.offset()) if same_file else (_OPEN_X_SCALE, 0.0)
        self._apply_orientation(self.revcomp_box.isChecked())
        self.view._set_view(*keep)

    def trace(self) -> st.SangerTrace | None:
        return self.view.trace()

    def _apply_orientation(self, reverse: bool) -> None:
        if self._forward is None:
            return
        self._show(self._forward.reverse_complemented() if reverse else self._forward)
        if self._alignment is not None:
            # Re-align the flipped read to the same stretch of reference.
            a = self._alignment
            shown = self.view.trace()
            aln = sa.align_to_window(shown.sequence, a.ref_window, a.window_offset,
                                     ref_name=a.ref_name, ref_path=a.ref_path,
                                     strand="-" if reverse else "+")
            self._set_alignment(aln)

    def _show(self, trace: st.SangerTrace) -> None:
        self.view.set_trace(trace)
        self._find_from = 0
        self._update_summary()
        self._on_selection(-1, -1)

    def _update_summary(self) -> None:
        trace = self.view.trace()
        if trace is None:
            return
        cs, ce = trace.clear_range()
        good = ce - cs
        q20 = trace.count_at_least(st.LOW_QUALITY)
        n_count = trace.sequence.count("N")
        # Judge by the reliable (≥ Q20) bases inside the good region: Mott
        # trimming keeps bases down to about Q13, which is not good enough alone.
        good_q20 = sum(1 for q in trace.quality[cs:ce] if q >= st.LOW_QUALITY)
        if good_q20 >= 400:
            verdict, color = "Good read", "#16a34a"
        elif good_q20 >= 100:
            verdict, color = "Partly usable", "#d97706"
        else:
            verdict, color = "Poor read", "#dc2626"
        region = f"bases {cs + 1}–{ce} ({good} bp)" if good else "none"
        parts = [
            f"<b>{trace.name}</b>",
            f"{trace.length} bases",
            f"mean Q{trace.mean_quality():.0f}",
            f"{q20} bases ≥ Q20 ({100 * q20 / max(1, trace.length):.0f}%)",
            f"{n_count} N",
            f"good region: {region}",
            f"<span style='color:{color}'><b>{verdict}</b></span>",
        ]
        if trace.reversed:
            parts.insert(1, "<i>reverse complement</i>")
        if not trace.has_traces:
            note = "<i>calls and quality only, no traces in this file</i>"
            companion = st.trace_companion(trace.path) if trace.path else None
            if companion is not None:
                note += f" (open <b>{companion.name}</b> for the chromatogram)"
            parts.insert(1, note)
        self.summary.setText(" · ".join(parts))
        info = trace.info
        tip = "<br>".join(f"{k}: {v}" for k, v in info.items() if v)
        self.summary.setToolTip(tip)

    # -- zoom / find / selection --------------------------------------------
    @staticmethod
    def _position_spin(parent: QWidget, tip: str) -> NoWheelSpinBox:
        spin = NoWheelSpinBox(parent)
        spin.setRange(1, 1)
        spin.setKeyboardTracking(False)
        spin.setFixedWidth(OVERVIEW_POSITION_SPIN_WIDTH)
        spin.setFixedHeight(18)
        style_compact_spin(spin)
        spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        spin.setGroupSeparatorShown(True)
        spin.setToolTip(tip)
        spin.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        return spin

    def _scale_to_slider(self, scale: float) -> int:
        lo, hi = self.view.fit_scale(), _MAX_X_SCALE
        if hi <= lo or scale <= lo:
            return 0
        frac = math.log(scale / lo) / math.log(hi / lo)
        return max(0, min(_SLIDER_MAX, round(_SLIDER_MAX * frac)))

    def _slider_to_scale(self, value: int) -> float:
        lo, hi = self.view.fit_scale(), _MAX_X_SCALE
        if hi <= lo:
            return lo
        return lo * (hi / lo) ** (max(0, min(_SLIDER_MAX, value)) / _SLIDER_MAX)

    def set_x_scale(self, scale: float, anchor_x: float | None = None) -> None:
        self.view.set_x_scale(scale, anchor_x)

    def _on_zoom_slider(self, value: int) -> None:
        if not self._syncing:
            self.view.set_x_scale(self._slider_to_scale(value))

    def _on_hbar(self, value: int) -> None:
        if not self._syncing:
            self.view.set_offset(value)

    def fit_read(self) -> None:
        self.view._set_view(self.view.fit_scale(), 0.0)

    def zoom_to_positions(self) -> None:
        """Select: zoom so the Position range fills the window, centred."""
        trace = self.view.trace()
        if trace is None or not trace.peaks:
            return
        a = max(1, min(self.pos_start.value(), self.pos_end.value())) - 1
        b = min(trace.length, max(self.pos_start.value(), self.pos_end.value())) - 1
        scale = self.view.x_scale()
        left = self.view._base_span(a)[0] / scale
        right = self.view._base_span(b)[1] / scale
        width = self.view.width()
        new = width * 0.95 / max(1e-6, right - left)
        self.view._set_view(new, self.view.offset())
        centre = (self.view.base_x(a) + self.view.base_x(b)) / 2
        self.view.set_offset(centre - width / 2)
        self.view.set_selection(a, b + 1)

    def _sync_zoom_controls(self) -> None:
        self._syncing = True
        try:
            self.zoom_slider.setValue(self._scale_to_slider(self.view.x_scale()))
            width = self.view.width()
            self.hbar.setRange(0, max(0, int(math.ceil(self.view.content_width() - width))))
            self.hbar.setPageStep(max(1, width))
            self.hbar.setSingleStep(max(1, width // 20))
            self.hbar.setValue(int(round(self.view.offset())))
        finally:
            self._syncing = False
        self._sync_positions()

    def _sync_positions(self) -> None:
        """Position boxes show the selection, else the bases in view."""
        trace = self.view.trace()
        if trace is None or not trace.peaks:
            return
        sel = self.view.selection()
        if sel is not None:
            a, b = sel[0] + 1, sel[1]
        else:
            first, last = self.view.visible_bases()
            a, b = first + 1, last + 1
        for spin, value in ((self.pos_start, a), (self.pos_end, b)):
            if spin.hasFocus():
                continue  # do not overwrite what is being typed
            spin.blockSignals(True)
            spin.setRange(1, max(1, trace.length))
            spin.setValue(value)
            spin.blockSignals(False)

    def _reset_find(self) -> None:
        self._find_from = 0

    def find_next(self) -> bool:
        trace = self.view.trace()
        query = "".join(self.find_edit.text().split()).upper()
        if trace is None or not query:
            return False
        seq = trace.sequence
        hit = seq.find(query, self._find_from)
        wrapped = False
        if hit < 0 and self._find_from > 0:
            hit = seq.find(query)
            wrapped = True
        if hit < 0:
            rc = st.reverse_complement(query)
            rc_hit = seq.find(rc) if rc != query else -1
            if rc_hit >= 0:
                self.status.setText(
                    f"“{query}” is not in this read, but its reverse complement is at "
                    f"{rc_hit + 1}. Tick Reverse complement to read it forward."
                )
            else:
                self.status.setText(f"“{query}” is not in this read.")
            return False
        self.view.set_selection(hit, hit + len(query))
        self.view.ensure_base_visible(hit)
        self._find_from = hit + 1
        if wrapped:
            self.status.setText(self.status.text() + "   (searched again from the start)")
        return True

    def _on_selection(self, start: int, end: int) -> None:
        self._sync_positions()
        trace = self.view.trace()
        if trace is None or start < 0:
            self.status.setText("Click a base to select it; drag or Shift+click to select more.")
            return
        quals = trace.quality[start:end]
        if end - start == 1:
            q = quals[0] if quals else 0
            self.status.setText(f"Base {start + 1}: {trace.sequence[start]}, quality Q{q}")
        else:
            mean = sum(quals) / max(1, len(quals))
            self.status.setText(
                f"Bases {start + 1}–{end} ({end - start} bp), mean Q{mean:.0f}: "
                f"{trace.sequence[start:end][:60]}{'…' if end - start > 60 else ''}"
            )

    # -- align to a reference ---------------------------------------------------
    def _reference_choices(self) -> list[tuple[str, Path]]:
        """(label, FASTA) for the project's reference genome, Manage Database
        nucleotide databases and references used before."""
        out: list[tuple[str, Path]] = []
        seen: set[str] = set()

        def add(label: str, path) -> None:
            try:
                path = Path(path).expanduser().resolve()
            except (OSError, TypeError, ValueError):
                return
            if str(path) in seen or not path.is_file():
                return
            seen.add(str(path))
            out.append((label, path))

        win = self.window()
        project = getattr(win, "_project", None)
        genome = None
        resolve = getattr(win, "_genome_path_resolved", None)
        if callable(resolve):
            try:
                genome = resolve()
            except Exception:  # noqa: BLE001 - best effort
                genome = None
        if genome is not None:
            try:
                import repeatviewer.views.tool_dialogs as tool_dialogs

                label = tool_dialogs.reference_genome_combo_label(project, genome)
            except Exception:  # noqa: BLE001
                label = genome.name
            add(f"Reference genome: {label}", genome)
        for path in _recent_references():
            add(Path(path).name, path)
        if project is not None:
            try:
                # Module imports (not ``from … import``): Python 3.15 lazy proxies.
                import repeatviewer.project as rv_project
                import repeatviewer.views.tool_dialogs as tool_dialogs

                for db in tool_dialogs.sorted_blast_databases(project,
                                                              rv_project.BLAST_MOLECULE_NUCL):
                    add(f"Database: {db.name}", db.source_fasta)
            except Exception:  # noqa: BLE001 - registry is best effort
                pass
        return out

    def _fill_align_menu(self) -> None:
        menu = self._align_menu
        menu.clear()
        has_read = self._forward is not None
        head = menu.addAction("Align This Read To")
        head.setEnabled(False)
        for label, path in self._reference_choices():
            act = menu.addAction(label, lambda p=path: self.align_to(p))
            act.setToolTip(str(path))
            act.setEnabled(has_read)
        act = menu.addAction("Choose a FASTA File…", self._choose_reference_and_align)
        act.setEnabled(has_read)
        menu.addSeparator()
        menu.addAction("Align Several Reads of One Clone…", self.align_several_reads)
        if self._alignment is not None:
            menu.addSeparator()
            menu.addAction("Clear Alignment", self.clear_alignment)

    def _choose_reference_and_align(self) -> None:
        path = self._ask_reference_file()
        if path is not None:
            self.align_to(path)

    def _ask_reference_file(self) -> Path | None:
        start = str(self._path.parent) if self._path is not None else str(Path.home())
        fn, _ = QFileDialog.getOpenFileName(
            self, "Reference to Align To", start,
            "FASTA (*.fa *.fasta *.fas *.fna *.fsa *.seq *.fa.gz *.fasta.gz *.fna.gz);;All files (*)")
        return Path(fn) if fn else None

    def align_to(self, reference: Path) -> None:
        """Align the read to ``reference`` in the background, then show it."""
        if self._forward is None or self._align_job is not None:
            return
        reference = Path(reference)
        _remember_reference(reference)
        trace = self._forward
        self._align_pool = _cf_thread.ThreadPoolExecutor(max_workers=1)

        def work():
            return sa.align_read(trace, sa.load_reference(reference), str(reference))

        self._align_job = (self._align_pool.submit(work), reference, trace)
        self.align_button.setEnabled(False)
        self.status.setText(f"Aligning to {reference.name}…")
        self._align_timer.start()

    def _poll_align_job(self) -> None:
        job = self._align_job
        if job is None:
            self._align_timer.stop()
            return
        future, reference, trace = job
        if not future.done():
            return
        self._align_timer.stop()
        self._align_job = None
        self._align_pool.shutdown(wait=False)
        self.align_button.setEnabled(True)
        if trace is not self._forward:
            return  # another file was opened meanwhile
        try:
            aln = future.result()
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.status.setText(f"Could not align to {reference.name}.")
            QMessageBox.information(self, "Align to Reference", str(exc))
            return
        self.show_alignment(aln)

    def show_alignment(self, aln) -> None:
        """Show ``aln``, flipping the read when it matches the other strand."""
        want_reverse = aln.strand == "-"
        if self.revcomp_box.isChecked() != want_reverse:
            self.revcomp_box.blockSignals(True)
            self.revcomp_box.setChecked(want_reverse)
            self.revcomp_box.blockSignals(False)
            keep = self.view.x_scale()
            self._alignment = None
            self._show(self._forward.reverse_complemented() if want_reverse else self._forward)
            self.view.set_x_scale(keep)
        self._set_alignment(aln)
        diffs = self._differences()
        first = aln.read_map()
        start = min(first) if first else 0
        self.view.ensure_base_visible(diffs[0] if diffs else start)

    def _set_alignment(self, aln) -> None:
        self._alignment = aln
        self.view.set_alignment(aln)
        if aln is None:
            self.align_bar.hide()
            return
        c = aln.counts()
        parts = [
            f"Aligned to <b>{html.escape(aln.ref_name)}</b> {aln.ref_start + 1:,}–{aln.ref_end:,}"
            + (" (read reverse complemented)" if aln.strand == "-" else ""),
            f"{100 * aln.identity():.1f}% identical" + (" (N not counted)" if c.get("N") else ""),
        ]
        bits = []
        for key, one, many in (("mismatch", "mismatch", "mismatches"), ("N", "N", "N"),
                               ("insertion", "extra base in the read", "extra bases in the read"),
                               ("deletion", "base missing from the read",
                                "bases missing from the read")):
            n = c.get(key, 0)
            if n:
                bits.append(f"{n} {one if n == 1 else many}")
        parts.append(", ".join(bits) if bits else "<span style='color:#16a34a'><b>no differences</b></span>")
        self.align_label.setText(" · ".join(parts))
        has = bool(self._differences())
        self.prev_diff.setEnabled(has)
        self.next_diff.setEnabled(has)
        self.align_bar.show()

    def _differences(self) -> list[int]:
        if self._alignment is None:
            return []
        return sorted({r for r, _k in self._alignment.differences()})

    def goto_difference(self, direction: int) -> int:
        """Select the next (1) or previous (-1) difference; returns its read index."""
        diffs = self._differences()
        if not diffs:
            return -1
        sel = self.view.selection()
        here = sel[0] if sel is not None else (-1 if direction > 0 else self.view.trace().length)
        if direction > 0:
            target = next((d for d in diffs if d > here), diffs[0])
        else:
            target = next((d for d in reversed(diffs) if d < here), diffs[-1])
        self.view.set_selection(target, target + 1)
        x = self.view.base_x(target)
        self.view.set_offset(x - self.view.width() / 2)
        kinds = [k for r, k in self._alignment.differences() if r == target]
        self.status.setText(f"Base {target + 1}: {', '.join(kinds)} "
                            f"({diffs.index(target) + 1} of {len(diffs)} differences)")
        return target

    def clear_alignment(self) -> None:
        self._set_alignment(None)

    def align_several_reads(self) -> None:
        """Pick reads of one clone, then a reference: open them in the contig view."""
        start = str(self._path.parent) if self._path is not None else str(Path.home())
        files, _ = QFileDialog.getOpenFileNames(
            self, "Reads of One Clone", start,
            "Sanger results (*.ab1 *.abi *.scf *.phd.1 *.phd);;All files (*)")
        if not files:
            return
        menu = QMenu(self)
        head = menu.addAction("Align them to")
        head.setEnabled(False)
        chosen: list[Path] = []
        for label, path in self._reference_choices():
            menu.addAction(label, lambda p=path: chosen.append(p))
        menu.addAction("Choose a FASTA File…",
                       lambda: chosen.append(self._ask_reference_file() or Path()))
        menu.exec(self.align_button.mapToGlobal(self.align_button.rect().bottomLeft()))
        if not chosen or not str(chosen[0]) or not chosen[0].is_file():
            return
        reference = chosen[0]
        _remember_reference(reference)
        reads = [Path(f) for f in files]
        out = reads[0].parent / f"{reference.stem}_sanger_contig.rvmap"
        k = 2
        while out.exists():
            out = reads[0].parent / f"{reference.stem}_sanger_contig_{k}.rvmap"
            k += 1
        self.status.setText(f"Aligning {len(reads)} reads to {reference.name}…")
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            out, problems = sa.build_contig_document(reads, reference, out)
        except sa.SangerAlignError as exc:
            QMessageBox.information(self, "Align Several Reads", str(exc))
            self.status.setText("")
            return
        finally:
            QGuiApplication.restoreOverrideCursor()
        self.status.setText(f"Saved {out.name}.")
        if problems:
            QMessageBox.information(self, "Align Several Reads",
                                    "Some reads were left out:\n\n" + "\n".join(problems))
        self.fileWritten.emit(out)
        self.openRequested.emit(out)

    # -- copy / save -----------------------------------------------------------
    def copy_selection(self) -> None:
        trace = self.view.trace()
        sel = self.view.selection()
        if trace is None or sel is None:
            self.status.setText("Select bases first (click or drag on the chromatogram).")
            return
        QGuiApplication.clipboard().setText(trace.sequence[sel[0]:sel[1]])
        self.status.setText(f"Copied {sel[1] - sel[0]} bases.")

    def _copy(self, *, trimmed: bool) -> None:
        trace = self.view.trace()
        if trace is None:
            return
        start, end = trace.clear_range() if trimmed else (0, trace.length)
        QGuiApplication.clipboard().setText(trace.sequence[start:end])
        self.status.setText(f"Copied {end - start} bases.")

    def read_text(self, fmt: str, *, trimmed: bool) -> str:
        trace = self.view.trace()
        if trace is None:
            return ""
        start, end = trace.clear_range() if trimmed else (0, trace.length)
        if fmt == "fastq":
            return trace.to_fastq(start, end)
        return trace.to_fasta(start, end)

    def suggested_path(self, fmt: str, *, trimmed: bool) -> Path:
        trace = self.view.trace()
        base = self._path if self._path is not None else Path.home() / "read.ab1"
        stem = base.stem
        if trace is not None and trace.reversed:
            stem += "_rc"
        if trimmed:
            stem += "_trimmed"
        return base.with_name(f"{stem}.{'fastq' if fmt == 'fastq' else 'fasta'}")

    def save_read(self, fmt: str, *, trimmed: bool) -> Path | None:
        trace = self.view.trace()
        if trace is None:
            return None
        if trimmed and trace.clear_range()[1] <= trace.clear_range()[0]:
            QMessageBox.information(self, "Save Good Region",
                                    "This read has no good-quality region to save.")
            return None
        suggested = self.suggested_path(fmt, trimmed=trimmed)
        filt = "FASTQ (*.fastq *.fq)" if fmt == "fastq" else "FASTA (*.fasta *.fa)"
        fn, _ = QFileDialog.getSaveFileName(self, "Save Read", str(suggested), filt)
        if not fn:
            return None
        out = Path(fn)
        try:
            out.write_text(self.read_text(fmt, trimmed=trimmed), encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, "Save Read", f"Could not write {out}:\n{exc}")
            return None
        self.status.setText(f"Saved {out.name}.")
        self.fileWritten.emit(out)
        return out


_RECENT_KEY = "sanger/recent_references"


def _recent_references() -> list[str]:
    value = QSettings().value(_RECENT_KEY, [])
    if isinstance(value, str):
        value = [value]
    return [str(v) for v in (value or []) if v]


def _remember_reference(path: Path) -> None:
    path = str(Path(path))
    items = [p for p in _recent_references() if p != path]
    QSettings().setValue(_RECENT_KEY, [path, *items][:6])
