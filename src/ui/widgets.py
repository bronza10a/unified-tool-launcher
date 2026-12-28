"""Reusable smooth UI widgets: animated ToggleSwitch and click-to-seek SmoothSlider."""

from __future__ import annotations

from PyQt6.QtCore import QEasingCurve, QPoint, QRectF, QSize, QVariantAnimation, Qt
from PyQt6.QtGui import QColor, QFontMetrics, QMouseEvent, QPainter, QPaintEvent
from PyQt6.QtWidgets import QCheckBox, QSlider, QStyle, QStyleOptionSlider, QWidget


def _lerp_color(c1: QColor, c2: QColor, t: float) -> QColor:
    return QColor(
        int(round(c1.red() + (c2.red() - c1.red()) * t)),
        int(round(c1.green() + (c2.green() - c1.green()) * t)),
        int(round(c1.blue() + (c2.blue() - c1.blue()) * t)),
        int(round(c1.alpha() + (c2.alpha() - c1.alpha()) * t)),
    )


class ToggleSwitch(QCheckBox):
    """Modern animated pill toggle switch inheriting QCheckBox signals/API."""

    _TRACK_W = 42
    _TRACK_H = 22
    _PAD = 3
    _GAP = 10

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pos = 1.0 if self.isChecked() else 0.0
        self._accent = QColor("#6C8CFF")
        self._track_off = QColor("#323846")
        self._knob_color = QColor("#FFFFFF")
        self._text_color = QColor("#E6E9F0")

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_step)
        self.toggled.connect(self._animate_to)

    def set_theme_colors(
        self,
        accent_hex: str,
        border_hex: str = "#323846",
        text_hex: str = "#E6E9F0",
    ) -> None:
        c_acc = QColor(accent_hex)
        if c_acc.isValid():
            self._accent = c_acc
        c_off = QColor(border_hex)
        if c_off.isValid():
            self._track_off = c_off
        c_txt = QColor(text_hex)
        if c_txt.isValid():
            self._text_color = c_txt
        self.update()

    def set_checked_silent(self, checked: bool) -> None:
        self._anim.stop()
        self.blockSignals(True)
        self.setChecked(checked)
        self.blockSignals(False)
        self._pos = 1.0 if checked else 0.0
        self.update()

    def _animate_to(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(target)
        self._anim.start()

    def _on_anim_step(self, value) -> None:
        self._pos = float(value)
        self.update()

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self.font())
        txt = self.text()
        w = self._TRACK_W + (self._GAP + fm.horizontalAdvance(txt) + 6 if txt else 2)
        h = max(self._TRACK_H + 6, fm.height() + 8)
        return QSize(w, h)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def hitButton(self, pos: QPoint) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        y = (self.height() - self._TRACK_H) / 2.0
        track_rect = QRectF(0.0, y, float(self._TRACK_W), float(self._TRACK_H))

        track_color = _lerp_color(self._track_off, self._accent, self._pos)
        if not self.isEnabled():
            track_color.setAlpha(105)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track_color)
        p.drawRoundedRect(track_rect, self._TRACK_H / 2.0, self._TRACK_H / 2.0)

        knob_d = self._TRACK_H - self._PAD * 2
        knob_x = self._PAD + (self._TRACK_W - self._PAD * 2 - knob_d) * self._pos
        knob_y = y + self._PAD
        knob_col = QColor(self._knob_color)
        if not self.isEnabled():
            knob_col.setAlpha(175)
        p.setBrush(knob_col)
        p.drawEllipse(QRectF(knob_x, knob_y, knob_d, knob_d))

        txt = self.text()
        if txt:
            tc = QColor(self._text_color)
            if not self.isEnabled():
                tc.setAlpha(120)
            p.setPen(tc)
            p.setFont(self.font())
            text_rect = QRectF(self._TRACK_W + self._GAP, 0.0, self.width() - self._TRACK_W - self._GAP, self.height())
            p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, txt)

        p.end()


class SmoothSlider(QSlider):
    """QSlider supporting instant click-to-seek and smooth drag with pointing-hand cursor."""

    def __init__(self, orientation: Qt.Orientation = Qt.Orientation.Horizontal, parent: QWidget | None = None) -> None:
        super().__init__(orientation, parent)
        self._dragging = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(24)

    def _value_from_pos(self, pos: QPoint) -> int:
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderGroove, self)
        handle = self.style().subControlRect(QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderHandle, self)
        if self.orientation() == Qt.Orientation.Horizontal:
            span = max(1, groove.width() - handle.width())
            offset = pos.x() - (groove.x() + handle.width() // 2)
        else:
            span = max(1, groove.height() - handle.height())
            offset = pos.y() - (groove.y() + handle.height() // 2)
        return QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), offset, span, opt.upsideDown)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self.setSliderDown(True)
            self.setValue(self._value_from_pos(event.position().toPoint()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            self.setValue(self._value_from_pos(event.position().toPoint()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def wheelEvent(self, event) -> None:
        event.ignore()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.setValue(self._value_from_pos(event.position().toPoint()))
            self.setSliderDown(False)
            self.sliderReleased.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)
